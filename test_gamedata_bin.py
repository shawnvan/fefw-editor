"""Unit tests for gamedata_bin.py, msbt.py, mod_project.py, and mod_tool.py."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import gamedata_bin as gb
import map_config as mc
import mod_project as mp
import mod_tool
import msbt

ROOT = Path(__file__).resolve().parent
GAMEDATA = ROOT / "GameData"
CNZH = ROOT / "CNzh"


class GameDataBinTests(unittest.TestCase):
    def test_roundtrip_representative_tables(self):
        samples = [
            GAMEDATA / "Chapter.bin",               # kind=1
            GAMEDATA / "BattleField.bin",           # kind=1 + kind=2 + u8[]
            GAMEDATA / "Dispos" / "SC11_07.bin",    # kind=2 v0x20251201
            GAMEDATA / "HubDispos" / "HubTemplate.bin",  # kind=2 v0x20220209 + empty groups
            GAMEDATA / "Person.bin",                # kind=1 + data[,] + unkeyed rows
            GAMEDATA / "Skill.bin",                 # s16[] + u8[] + data[,]
            GAMEDATA / "Dungeon.bin",               # s8[]
            GAMEDATA / "FacilityScene.bin",         # f32[]
        ]
        for path in samples:
            if not path.is_file():
                continue
            with self.subTest(file=path.name):
                bf1 = gb.read_bin(path)
                raw = gb.write_bin(bf1)
                bf2 = gb.read_bin(raw)
                self.assertEqual(gb.diff_bins(bf1, bf2), {"tables": {}})
                self.assertEqual(len(bf1.tables), len(bf2.tables))

    def test_edit_dispos_enemy_and_drop_roundtrip(self):
        dispos_path = GAMEDATA / "Dispos" / "SC11_07.bin"
        if not dispos_path.is_file():
            self.skipTest("GameData/Dispos/SC11_07.bin not present")
        bf = gb.read_bin(dispos_path)
        edited = copy.deepcopy(bf)
        tbl = edited.table("配置")
        self.assertIsNotNone(tbl)
        enemy_grp = next(g for g in tbl.groups if g.name == "Enemy")
        boss = enemy_grp.rows[0]
        self.assertEqual(boss.values["個人"], "PID_SC11_07_ヌッツォ")
        boss.values["レベル"] = 25
        boss.values["アイテム１"] = "IID_銀の剣"
        boss.values["落下１"] = 1

        rebuilt = gb.read_bin(gb.write_bin(edited))
        diff = gb.diff_bins(bf, rebuilt)
        enemy_diff = diff["tables"]["配置"]["groups"]["Enemy"]["modified"][0]["changes"]
        self.assertEqual(enemy_diff["レベル"], {"from": 0, "to": 25})
        self.assertEqual(enemy_diff["アイテム１"], {"from": "IID_鉄の剣", "to": "IID_銀の剣"})
        self.assertEqual(enemy_diff["落下１"], {"from": 0, "to": 1})

    def test_cli_verify_dispos_sample(self):
        dispos_path = GAMEDATA / "Dispos" / "M000.bin"
        if not dispos_path.is_file():
            self.skipTest("GameData/Dispos/M000.bin not present")
        rc = mod_tool.main(["verify", str(dispos_path)])
        self.assertEqual(rc, 0)

    def test_msbt_patch_and_roundtrip(self):
        person_msg = CNZH / "Person.msbt.zst"
        if not person_msg.is_file():
            self.skipTest("CNzh/Person.msbt.zst not present")
        doc = msbt.load_doc(str(person_msg))
        orig = doc.get_texts()
        doc.set_text("MPID_TestCustom", "测试角色")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "Person.msbt.zst"
            msbt.save_doc(doc, str(out_path))
            reloaded = msbt.read(str(out_path))
            self.assertEqual(reloaded["MPID_TestCustom"], "测试角色")
            self.assertEqual(len(reloaded), len(orig) + 1)
            for k, v in orig.items():
                self.assertEqual(reloaded[k], v)

    def test_mod_project_build_map_and_text_mod(self):
        dispos_path = GAMEDATA / "Dispos" / "SC11_07.bin"
        terrain_path = GAMEDATA / "Terrains" / "Tr005.txt"
        person_msg = CNZH / "Person.msbt.zst"
        if not (dispos_path.is_file() and terrain_path.is_file() and person_msg.is_file()):
            self.skipTest("Local GameData/CNzh fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "proj"
            out_romfs = tmp_path / "out_romfs"

            # Prepare a synthetic patch project modifying Dispos, Terrain chest, and MSBT
            bf = gb.read_bin(dispos_path)
            mod_bf = copy.deepcopy(bf)
            mod_bf.table("配置").groups[1].rows[0].values["落下１"] = 1
            patch = mp.build_bin_patch(bf, mod_bf)
            gd_patch = proj / "patches" / "gamedata" / "Dispos" / "SC11_07.bin.patch.json"
            gd_patch.parent.mkdir(parents=True, exist_ok=True)
            gd_patch.write_text(json.dumps(patch, ensure_ascii=False), encoding="utf-8")

            terr_obj = json.loads(terrain_path.read_text(encoding="utf-8"))
            terr_obj["submaps"][1]["unders"].append({"tid": "TID_宝箱_下", "x": 10, "z": 10})
            terr_patch = proj / "patches" / "terrains" / "Tr005.txt.json"
            terr_patch.parent.mkdir(parents=True, exist_ok=True)
            terr_patch.write_text(json.dumps(terr_obj, ensure_ascii=False), encoding="utf-8")

            msg_patch = proj / "patches" / "msg" / "CNzh" / "Person.msbt.zst.json"
            msg_patch.parent.mkdir(parents=True, exist_ok=True)
            msg_patch.write_text(json.dumps({"added": {"MPID_Veyle": "贝珥"}}, ensure_ascii=False), encoding="utf-8")

            counts = mp.build_mod(ROOT, proj, out_romfs)
            self.assertEqual(counts, {"assets": 0, "gamedata": 1, "terrains": 1, "msg": 1})

            rebuilt_dispos = gb.read_bin(out_romfs / "GameData" / "Dispos" / "SC11_07.bin")
            self.assertEqual(rebuilt_dispos.table("配置").groups[1].rows[0].values["落下１"], 1)

            rebuilt_terr = json.loads((out_romfs / "GameData" / "Terrains" / "Tr005.txt").read_text(encoding="utf-8"))
            self.assertIn({"tid": "TID_宝箱_下", "x": 10, "z": 10}, rebuilt_terr["submaps"][1]["unders"])

            rebuilt_msg = msbt.read(str(out_romfs / "Msg" / "CNzh" / "Person.msbt.zst"))
            self.assertEqual(rebuilt_msg["MPID_Veyle"], "贝珥")

    def test_map_config_session_edit_preset_chests_and_export(self):
        if not (GAMEDATA / "BattleField.bin").is_file():
            self.skipTest("Local GameData not present")
        sess = mc.MapConfigSession(ROOT)
        st = sess.stage_by_id("SC11_07")
        self.assertIsNotNone(st)
        self.assertIn("哈尔·哈里族", st.title)

        # Verify initial chests
        sub_c, base_c = sess.stage_chests(st)
        self.assertEqual(len(sub_c), 1)
        self.assertEqual((sub_c[0]["x"], sub_c[0]["z"]), (2, 15))

        # Add and update a chest
        sess.add_chest(st, 10, 14, "TID_宝箱_上")
        sub_c2, _ = sess.stage_chests(st)
        self.assertEqual(len(sub_c2), 2)
        sess.update_chest(st, sub_c2[1]["under_index"], 11, 14, "TID_宝箱_左")

        # Run preset on SC11_07: +2 levels, +3 stats, drop all items, add drop to dropless enemies
        # Ensure shared PIDs like PID_SC11_07_兵士 are only scaled ONCE in Person.bin!
        rep = sess.apply_preset(
            ["SC11_07"],
            level_delta=2,
            stat_add=3,
            stat_scale=1.0,
            drop_mode="all",
            add_drop_item="IID_金塊",
        )
        self.assertEqual(rep["stages"], 1)
        self.assertEqual(rep["enemies"], 25)
        self.assertEqual(rep["persons_tuned"], 6)

        nuzzo = sess.person_row("PID_SC11_07_ヌッツォ")
        soldier = sess.person_row("PID_SC11_07_兵士")
        self.assertEqual(nuzzo.values["HP"], 29)  # 26 + 3
        self.assertEqual(soldier.values["HP"], 3)  # 0 + 3 (scaled once, not 15 times!)

        with tempfile.TemporaryDirectory() as tmp:
            out_romfs = Path(tmp) / "romfs"
            out_proj = Path(tmp) / "proj"
            manifest = sess.export_project(out_proj)
            self.assertIn("Dispos/SC11_07.bin", manifest["gamedata_patches"])
            self.assertIn("Person.bin", manifest["gamedata_patches"])
            self.assertIn("BattleField.bin", manifest["gamedata_patches"])
            self.assertIn("Tr005.txt", manifest["terrain_patches"])

            counts = sess.export_romfs(out_romfs)
            self.assertEqual(counts["gamedata"], 3)
            self.assertEqual(counts["terrains"], 1)

            rebuilt_dispos = gb.read_bin(out_romfs / "GameData" / "Dispos" / "SC11_07.bin")
            en0 = rebuilt_dispos.table("配置").groups[1].rows[0]
            self.assertEqual(en0.values["落下１"], 1)
            self.assertEqual(en0.values["落下２"], 1)
            rebuilt_terr = json.loads((out_romfs / "GameData" / "Terrains" / "Tr005.txt").read_text(encoding="utf-8"))
            sc_sm = next(s for s in rebuilt_terr["submaps"] if s["name"] == "SC11_07")
            self.assertIn({"tid": "TID_宝箱_左", "x": 11, "z": 14}, sc_sm["unders"])

    def test_terrain_stride_and_grid_metadata(self):
        if not (GAMEDATA / "Terrains" / "Tr004.txt").is_file() or not (GAMEDATA / "Terrain.bin").is_file():
            self.skipTest("GameData terrain assets not present")
        sess = mc.MapConfigSession(ROOT)

        rgb, zh, _kind = sess.catalog.terrain_info("TID_宝箱_下")
        self.assertEqual(zh, "宝箱")
        self.assertTrue(any(c > 0 for c in rgb))

        tr004_stage = next((s for s in sess.stages() if s.terrain_name == "Tr004"), None)
        self.assertIsNotNone(tr004_stage)
        _sub_c, base_c = sess.stage_chests(tr004_stage)
        base_coords = {(c["x"], c["z"]): c["tid"] for c in base_c}
        self.assertEqual(base_coords.get((2, 2)), "TID_宝箱_下")
        self.assertEqual(base_coords.get((18, 18)), "TID_宝箱_上")

        sc11 = sess.stage_by_id("SC11_07")
        grid = sess.stage_terrain_grid(sc11)
        self.assertIsNotNone(grid)
        self.assertEqual(len(grid["unders"]), grid["height"])
        self.assertEqual(len(grid["unders"][0]), grid["width"])
        self.assertIsNotNone(grid["submap"])
        ox, oz, sx, sz = grid["submap"]
        self.assertGreater(sx, 0)
        self.assertGreater(sz, 0)
        self.assertTrue(0 <= ox < grid["width"])
        self.assertTrue(0 <= oz < grid["height"])

    def test_map_canvas_gui_smoke(self):
        if not (GAMEDATA / "BattleField.bin").is_file() or not (GAMEDATA / "Terrains" / "Tr005.txt").is_file():
            self.skipTest("GameData assets not present")
        import tkinter as tk
        from map_canvas import DEFAULT_PALETTE
        from map_config_ui import MapConfigEditorFrame

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        try:
            frame = MapConfigEditorFrame(root, DEFAULT_PALETTE, lambda _s: None)
            frame.pack(fill="both", expand=True)
            frame.load_session(ROOT)
            sess = frame.session
            self.assertIsNotNone(sess)
            frame.stage_tree.selection_set("SC11_07")
            frame._on_stage_select()
            root.update_idletasks()

            canvas_frame = frame.map_canvas
            self.assertIsNotNone(canvas_frame._grid_data)
            self.assertGreater(len(canvas_frame._tile_units), 0)

            (ux, uz), units_at_tile = next(iter(canvas_frame._tile_units.items()))
            desc = canvas_frame.describe_tile(ux, uz)
            self.assertIn(f"({ux}, {uz})", desc)

            # Click unit tile -> selects unit in MapConfigEditorFrame
            canvas_frame.click_tile(ux, uz)
            self.assertIsNotNone(frame._cur_unit)
            self.assertEqual(frame._cur_unit[0], units_at_tile[0]["group"])
            self.assertEqual(frame._cur_unit[1], units_at_tile[0]["row_idx"])

            # Move selected unit via map click
            new_x = 1 if ux != 1 else 2
            new_z = 1 if uz != 1 else 2
            canvas_frame.set_interaction_mode("move_unit")
            canvas_frame.click_tile(new_x, new_z)
            _, _, moved_row = frame._cur_unit
            self.assertEqual(moved_row.values["配置X"], new_x)
            self.assertEqual(moved_row.values["配置Z"], new_z)
            self.assertEqual(frame.u_vars["x"].get(), str(new_x))
            self.assertEqual(frame.u_vars["z"].get(), str(new_z))
            self.assertEqual(sess.dirty_summary(), (1, 0))
            self.assertIn("Dispos/SC11_07.bin", sess._dirty_bins)

            # Place a new submap chest via map click
            sub_before, _ = sess.stage_chests(frame._cur_stage)
            canvas_frame.set_interaction_mode("place_chest")
            canvas_frame.click_tile(10, 12)
            sub_after, _ = sess.stage_chests(frame._cur_stage)
            self.assertEqual(len(sub_after), len(sub_before) + 1)
            self.assertEqual((sub_after[-1]["x"], sub_after[-1]["z"]), (10, 12))
            self.assertEqual(sess.dirty_summary(), (1, 1))
            self.assertIn("Tr005.txt", sess._dirty_terrains)
        finally:
            root.destroy()

    def test_resolve_mod_layouts_romfs_and_g0_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1. Standard RomFS (case-insensitive)
            rom_mod = t / "RomMod"
            rom_gd = rom_mod / "RomFS" / "GameData"
            rom_gd.mkdir(parents=True)
            self.assertEqual(mp.resolve_mod_data_root(rom_mod), rom_mod / "RomFS")
            self.assertEqual(mp.resolve_mod_gamedata_dir(rom_mod), rom_gd)
            self.assertEqual(mp.resolve_mod_data_root(rom_gd), rom_mod / "RomFS")
            self.assertEqual(mp.resolve_mod_gamedata_dir(rom_gd), rom_gd)

            # 2. DLL mod with g0-data layout and mods/<single_mod> wrapper
            pack = t / "PackRoot"
            g0_mod = pack / "mods" / "MainMod"
            g0_gd = g0_mod / "g0-data" / "GameData"
            g0_gd.mkdir(parents=True)
            (g0_mod / "exefs").mkdir()
            (pack / "mods" / "_DisabledMod" / "romfs" / "GameData").mkdir(parents=True)

            self.assertEqual(mp.resolve_mod_data_root(g0_mod), g0_mod / "g0-data")
            self.assertEqual(mp.resolve_mod_gamedata_dir(g0_mod), g0_gd)
            self.assertEqual(mp.resolve_mod_data_root(g0_mod / "g0-data"), g0_mod / "g0-data")
            self.assertEqual(mp.resolve_mod_gamedata_dir(g0_gd), g0_gd)
            # Single enabled mod inside mods/ is auto-resolved; disabled _DisabledMod is ignored
            self.assertEqual(mp.resolve_mod_data_root(pack), g0_mod / "g0-data")
            self.assertEqual(mp.resolve_mod_gamedata_dir(pack), g0_gd)

            # Adding a second enabled mod makes pack ambiguous -> returns pack itself
            (pack / "mods" / "SecondMod" / "romfs" / "GameData").mkdir(parents=True)
            self.assertEqual(mp.resolve_mod_data_root(pack), pack)

            # 3. Flat directory containing .bin files directly
            flat = t / "FlatBins"
            flat.mkdir()
            (flat / "Person.bin").write_bytes(b"")
            self.assertEqual(mp.resolve_mod_data_root(flat), flat)
            self.assertEqual(mp.resolve_mod_gamedata_dir(flat), flat)

            # 4. macOS metadata helper
            self.assertTrue(mp.is_macos_metadata(".DS_Store"))
            self.assertTrue(mp.is_macos_metadata("._Person.bin"))
            self.assertFalse(mp.is_macos_metadata("Person.bin"))

    def test_item_config_mymod_edit_clone_export_and_g0_sync(self):
        import shutil
        import item_config as ic

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Item.bin").is_file():
            self.skipTest("myMod 我画猪猪-主Mod not present")
        if not (GAMEDATA / "Item.bin").is_file():
            self.skipTest("Vanilla GameData/Item.bin not present")

        sess = ic.ItemConfigSession(ROOT, mymod_dir)
        tbl = sess.items_table()
        self.assertEqual(len(tbl.rows), 2908)
        self.assertEqual(sess.item_name("IID_G0_FlameLance"), "炎枪")

        # Verify status detection
        dora_idx = next(i for i, r in enumerate(tbl.rows) if r.key == "IID_ドーラ△")
        self.assertEqual(sess.row_status(dora_idx).origin_status, "mod_modified")
        flame_idx = next(i for i, r in enumerate(tbl.rows) if r.key == "IID_G0_FlameLance")
        self.assertEqual(sess.row_status(flame_idx).origin_status, "mod_added")

        # Cross-reference check (now localized to CNzh!)
        refs = sess.find_item_references("IID_G0_FlameLance")
        self.assertTrue(any("旺达尔商会" in s for s in refs["shops"]))
        self.assertEqual(sess.shop_group_label("帝都ダグシオン_武器屋"), "帝都鞑古席翁 · 武器店")
        self.assertEqual(sess.skill_name("SID_騎兵有効"), "对骑兵有效")
        damina = sess.describe_skill("SID_ダ・ミナの剣効果")
        self.assertIsNotNone(damina)
        self.assertIn("+10", damina["help"])

        # Edit stats, skills, flags, and MSBT name
        sess.update_item_row(
            flame_idx,
            {"威力": 18, "値段": 5500, "フラグ": "0x00000003", "装備スキル": "SID_G0_FireBreath"},
            name_zh="烈焰魔枪",
        )
        self.assertEqual(tbl.rows[flame_idx].values["威力"], 18)
        self.assertEqual(sess.item_name("IID_G0_FlameLance"), "烈焰魔枪")
        self.assertTrue(sess.row_status(flame_idx).session_edited)

        # Clone a new item
        clone_idx = sess.clone_item_row(
            flame_idx, "IID_G0_TestSuperLance",
            new_name_label="MIID_G0_TestSuperLance", new_name_zh="测试神枪",
        )
        self.assertEqual(len(tbl.rows), 2909)
        self.assertEqual(sess.item_name("IID_G0_TestSuperLance"), "测试神枪")

        # Edit shop & lottery & value
        shop_idx = sess.add_shop_row("帝都ダグシオン_武器屋", "IID_G0_TestSuperLance", price=7777, stock=3)
        sess.update_shop_row("帝都ダグシオン_武器屋", shop_idx, {"割引率": 10})
        lot_idx = sess.add_lottery_row("質素な武具箱", "IID_G0_TestSuperLance", weight=25, cond=["1部"])
        sess.update_value_row(1, 120, 60)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Export standalone romfs + patch project
            out_romfs = t / "out_romfs"
            counts = sess.export_romfs(out_romfs)
            self.assertEqual(counts["gamedata"], 3)
            self.assertEqual(counts["msg"], 2)
            self.assertTrue((out_romfs / "Msg" / "CNzh" / "Skill.msbt.zst").is_file())

            rebuilt = gb.read_bin(out_romfs / "GameData" / "Item.bin")
            self.assertEqual(len(rebuilt.table("アイテム").rows), 2909)
            self.assertEqual(rebuilt.table("アイテム").rows[flame_idx].values["威力"], 18)
            self.assertEqual(rebuilt.table("アイテム").rows[clone_idx].key, "IID_G0_TestSuperLance")
            self.assertEqual(rebuilt.table("価値").rows[1].values["必要因果値"], 120)
            rebuilt_msgs = msbt.read(str(out_romfs / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(rebuilt_msgs["MIID_G0_TestSuperLance"], "测试神枪")

            out_proj = t / "proj"
            manifest = sess.export_project(out_proj)
            self.assertEqual(manifest["gamedata_patches"], ["Item.bin", "Legion.bin", "Skill.bin"])
            self.assertEqual(manifest["msg_patches"], ["CNzh/Item.msbt.zst", "CNzh/Skill.msbt.zst"])

            # 2. Save back into a temporary copy of myMod g0-data and verify .plan + resources.bin sync
            copy_mod = t / "我画猪猪-主Mod"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/GameData/Skill.bin",
                        "g0-data/Msg/CNzh/Item.msbt.zst", "g0-data/Msg/CNzh/Item.msbt.zst.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = copy_mod / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)
            shutil.copytree(mymod_dir / "src", copy_mod / "src")

            save_res = sess.save_to_mod_dir(copy_mod / "g0-data")
            self.assertTrue(save_res["g0_synced"])
            self.assertTrue((copy_mod / "g0-data" / "GameData" / "Item.bin.bak").is_file())
            saved_sha = ic._sha256_bytes((copy_mod / "g0-data" / "GameData" / "Item.bin").read_bytes()).hex()
            saved_manifest = json.loads((copy_mod / "resource-manifest.json").read_text(encoding="utf-8"))
            item_ent = next(f for f in saved_manifest["files"] if f["path"] == "GameData/Item.bin")
            self.assertEqual(item_ent["source_sha256"], saved_sha)
            # Ensure Item.bin.plan starts with G0TP and is readable
            self.assertTrue((copy_mod / "g0-data" / "GameData" / "Item.bin.plan").read_bytes().startswith(b"G0TP\x03\x00\x00\x00"))
            self.assertEqual(lot_idx >= 0, True)

        # Verify refined classification & cross-file linked entity lookup (Legion / Skill / Person / Lottery)
        self.assertEqual(ic.classify_item("IID_G0_Legion_LID_ダグザ戦士隊", 14, 25), ("军团契约", "军团契约"))
        self.assertEqual(ic.classify_item("IID_G0_TH_Book_Sword_Prowess_Lv1", 14, 16), ("特技书/魔导书/档案", "特技书"))
        self.assertEqual(ic.classify_item("IID_G0_MagicBook_A4B6895F084E35BD", 14, 16), ("特技书/魔导书/档案", "魔导书"))
        self.assertEqual(ic.classify_item("IID_G0_Mount_Horse", 14, 25), ("坐骑契约", "坐骑契约"))
        self.assertEqual(ic.classify_item("IID_G0_Recruit_Dag", 14, 25), ("招募/遣散契约", "招募契约"))

        leg_item = sess.find_item_row("IID_G0_Legion_LID_G0_TH_Church_of_Seiros_Soldiers")
        self.assertIsNotNone(leg_item)
        leg_info = sess.linked_entity_info(leg_item)
        self.assertEqual(leg_info["kind"], "legion")
        self.assertEqual(leg_info["legion"]["gambit"]["sid"], "SID_G0_TH_Gambit_Disturbance")
        self.assertEqual(leg_info["legion"]["row"].values["守備"], 1)

        # Edit linked Legion.bin row directly
        sess.update_legion_row("LID_G0_TH_Church_of_Seiros_Soldiers", {"守備": 3, "人数": 8})
        self.assertTrue(sess._legion_dirty)

        box_info = sess.linked_entity_info(sess.find_item_row("IID_G0_WeaponBox_0"))
        self.assertGreater(len(box_info["lottery"]), 0)

        # Verify crest-gated weapon analysis & Skill.bin editing (e.g. 天帝之剑)
        creator = sess.find_item_row("IID_G0_TH_Weapon_Sword_of_the_Creator")
        self.assertIsNotNone(creator)
        canalysis = sess.crest_weapon_analysis(creator)
        self.assertTrue(canalysis["has_resonance"])
        self.assertEqual(canalysis["gates"], ["SID_G0_TH_WeaponGate_62"])
        self.assertEqual(canalysis["art_desc"]["crest_info"], ("SID_G0_TH_Crest_Flames", "炎之纹章"))
        self.assertEqual(canalysis["target_crest_sid"], "SID_G0_TH_Crest_Flames")
        self.assertIsNotNone(canalysis["creator_range_row"])

        # Unlock art crest condition & CreatorRange in Skill.bin
        sess.update_skill_row("SID_G0_TH_Art_Ruptured_Heaven", {"引数１": 0, "比較": 0, "物攻": 12})
        sess.set_creator_range_unlocked(True)
        self.assertTrue(sess._skill_dirty)

        # Save back into a temporary copy of myMod g0-data and verify .plan + resources.bin sync
        with tempfile.TemporaryDirectory() as tmp2:
            t2 = Path(tmp2)
            copy_mod = t2 / "我画猪猪-主Mod"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/GameData/Legion.bin", "g0-data/GameData/Legion.bin.plan",
                        "g0-data/GameData/Skill.bin", "g0-data/GameData/Skill.bin.plan",
                        "g0-data/Msg/CNzh/Item.msbt.zst", "g0-data/Msg/CNzh/Item.msbt.zst.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = copy_mod / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)
            shutil.copytree(mymod_dir / "src", copy_mod / "src")

            save_res2 = sess.save_to_mod_dir(copy_mod / "g0-data")
            self.assertTrue(save_res2["g0_synced"])
            self.assertTrue(any("Legion.bin" in f for f in save_res2["files"]))
            self.assertTrue(any("Skill.bin" in f for f in save_res2["files"]))
            rebuilt_legion = gb.read_bin(copy_mod / "g0-data" / "GameData" / "Legion.bin")
            lrow = next(r for r in rebuilt_legion.table("軍団兵").rows if r.key == "LID_G0_TH_Church_of_Seiros_Soldiers")
            self.assertEqual(lrow.values["守備"], 3)
            self.assertEqual(lrow.values["人数"], 8)
            rebuilt_skill = gb.read_bin(copy_mod / "g0-data" / "GameData" / "Skill.bin")
            arow = next(r for r in rebuilt_skill.table("スキル").rows if r.key == "SID_G0_TH_Art_Ruptured_Heaven")
            self.assertEqual(arow.values["引数１"], 0)
            self.assertEqual(arow.values["物攻"], 12)
            crow = next(r for r in rebuilt_skill.table("スキル").rows if r.key == "SID_G0_TH_WeaponEffect_CreatorRange")
            self.assertEqual(crow.values["引数１"], 0)

    def test_item_config_gui_smoke(self):
        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Item.bin").is_file():
            self.skipTest("myMod 我画猪猪-主Mod not present")
        import tkinter as tk
        from item_config_ui import ItemConfigEditorFrame
        from mod_viewer import PALETTE

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        try:
            frame = ItemConfigEditorFrame(root, PALETTE, lambda _s: None)
            frame.pack(fill="both", expand=True)
            frame.load_session(ROOT, mymod_dir)
            root.update_idletasks()
            self.assertIsNotNone(frame.session)

            # Filter for flame lance (with and without hide_derived) and select it
            frame._item_q.set("IID_G0_FlameLance")
            root.update_idletasks()
            self.assertGreaterEqual(len(frame.item_tree.get_children()), 1)
            frame._hide_derived.set(True)
            frame._refresh_item_list()
            children = frame.item_tree.get_children()
            self.assertEqual(len(children), 1)
            frame.item_tree.selection_set(children[0])
            frame._on_item_select()
            self.assertEqual(frame._name_zh_var.get(), "炎枪")

            # Modify price and commit
            frame.i_vars["値段"].set("4500")
            frame._apply_item_edit()
            self.assertEqual(frame.session.items_table().rows[frame._cur_item_idx].values["値段"], 4500)

            # Select a Legion voucher item and verify linked Legion.bin editor populates & commits
            frame._item_cat.set("军团契约")
            frame._item_q.set("LID_G0_TH_Church_of_Seiros_Soldiers")
            root.update_idletasks()
            lkids = frame.item_tree.get_children()
            self.assertEqual(len(lkids), 1)
            frame.item_tree.selection_set(lkids[0])
            frame._on_item_select()
            self.assertEqual(frame._cur_legion_lid, "LID_G0_TH_Church_of_Seiros_Soldiers")
            self.assertEqual(frame._legion_vars["人数"].get(), "6")
            frame._legion_vars["守備"].set("4")
            frame._apply_legion_edit()
            self.assertEqual(
                frame.session.find_legion_row("LID_G0_TH_Church_of_Seiros_Soldiers").values["守備"], 4
            )

            # Select Sword of the Creator and test crest-gate & Skill.bin UI editing
            frame._item_cat.set("剑")
            frame._item_q.set("IID_G0_TH_Weapon_Sword_of_the_Creator")
            root.update_idletasks()
            ckids = frame.item_tree.get_children()
            self.assertEqual(len(ckids), 1)
            frame.item_tree.selection_set(ckids[0])
            frame._on_item_select()
            self.assertEqual(frame._cur_art_sid, "SID_G0_TH_Art_Ruptured_Heaven")
            self.assertIn("2051", frame._art_vars["引数１"].get())
            frame._unlock_art_crest()
            self.assertIn("0", frame._art_vars["引数１"].get())
            frame._toggle_creator_range()
            self.assertEqual(
                frame.session.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange").values["引数１"], 0
            )
        finally:
            root.destroy()

    def test_p1_p2_save_security_atomicity_export_validation_and_msbt_status(self):
        import shutil
        import sys
        from unittest import mock
        import zstandard
        import g0_plan
        import item_config as ic

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Item.bin").is_file():
            self.skipTest("myMod 我画猪猪-主Mod not present")
        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Item.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        # P2.3: Baseline Legion.bin / Skill.bin diffs in myMod must export without session dirty flags
        sess_ro = ic.ItemConfigSession(ROOT, mymod_dir)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rom_all = t / "rom_all"
            proj_all = t / "proj_all"
            cnt_all = sess_ro.export_romfs(rom_all)
            self.assertEqual(cnt_all["gamedata"], 3)  # Item.bin, Legion.bin, Skill.bin
            self.assertTrue((rom_all / "GameData" / "Legion.bin").is_file())
            self.assertTrue((rom_all / "GameData" / "Skill.bin").is_file())
            man_all = sess_ro.export_project(proj_all)
            self.assertIn("Legion.bin", man_all["gamedata_patches"])
            self.assertIn("Skill.bin", man_all["gamedata_patches"])

        # P1.1 & P1.2: G0 save ignores mod/src/ code, generates .plan even without src/, verifies merged result,
        # and rolls back cleanly on truncated resources.bin without corrupting Item.bin
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_copy = t / "van"
            (van_copy / "GameData").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", van_copy / "GameData" / "Item.bin")

            mod_no_src = t / "mod_no_src"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = mod_no_src / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)

            # Also test poison src/ module (P1.1) -> must NOT execute or alter sys.path
            poison_dir = mod_no_src / "src" / "recomp_port" / "native_dll"
            poison_dir.mkdir(parents=True)
            sentinel = t / "pwned.txt"
            (poison_dir / "table_merge.py").write_text(
                f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('pwned', encoding='utf-8')\n"
                "raise RuntimeError('should never import mod src')\n",
                encoding="utf-8",
            )

            s_g0 = ic.ItemConfigSession(ROOT, mod_no_src)
            wood_idx = next(i for i, r in enumerate(s_g0.items_table().rows) if r.key == "IID_木製の剣")
            orig_power = s_g0.items_table().rows[wood_idx].values["威力"]
            new_power = 3 if orig_power != 3 else 4
            s_g0.update_item_row(wood_idx, {"威力": new_power})
            sys_path_before = list(sys.path)
            save_res = s_g0.save_to_mod_dir()
            self.assertTrue(save_res["g0_synced"])
            self.assertFalse(sentinel.exists())
            self.assertEqual(sys.path, sys_path_before)

            # Verify saved Item.bin.plan actually merges wooden sword power == new_power onto vanilla
            van_bytes = (GAMEDATA / "Item.bin").read_bytes()
            saved_bytes = (mod_no_src / "g0-data" / "GameData" / "Item.bin").read_bytes()
            expected_plan = g0_plan.encode_table_plan(g0_plan.plan_table(van_bytes, saved_bytes))
            self.assertEqual((mod_no_src / "g0-data" / "GameData" / "Item.bin.plan").read_bytes(), expected_plan)
            merged_bytes, merge_info = g0_plan.merge_table(
                van_bytes, saved_bytes, g0_plan.plan_table(van_bytes, saved_bytes)
            )
            self.assertEqual(merge_info["conflicts"], [])
            merged_bf = gb.read_bin(merged_bytes)
            m_wood = next(r for r in merged_bf.table("アイテム").rows if r.key == "IID_木製の剣")
            self.assertEqual(m_wood.values["威力"], new_power)

            # Truncated resources.bin must fail BEFORE touching Item.bin
            mod_bad = t / "mod_bad"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = mod_bad / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)
            orig_item_sha = ic._sha256_bytes((mod_bad / "g0-data" / "GameData" / "Item.bin").read_bytes())
            res_p = mod_bad / "g0-data" / "resources.bin"
            res_p.write_bytes(res_p.read_bytes()[:40])
            s_bad = ic.ItemConfigSession(ROOT, mod_bad)
            s_bad.update_item_row(wood_idx, {"威力": 9})
            with self.assertRaises(ValueError):
                s_bad.save_to_mod_dir()
            self.assertEqual(
                ic._sha256_bytes((mod_bad / "g0-data" / "GameData" / "Item.bin").read_bytes()),
                orig_item_sha,
            )
            self.assertFalse((mod_bad / "g0-data" / "GameData" / "Item.bin.bak").exists())

            # P1.3: Vanilla target must be rejected for save_to_mod_dir, export_romfs, and export_project
            (van_copy / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(CNZH / "Item.msbt.zst", van_copy / "Msg" / "CNzh" / "Item.msbt.zst")
            van_item_sha = ic._sha256_bytes((van_copy / "GameData" / "Item.bin").read_bytes())
            s_van_target = ic.ItemConfigSession(van_copy, van_copy)
            s_van_target.update_item_row(0, {"威力": 99})
            with self.assertRaises(ValueError):
                s_van_target.save_to_mod_dir()
            with self.assertRaises(ValueError):
                s_van_target.save_to_mod_dir(van_copy / "GameData")
            with self.assertRaises(ValueError):
                s_van_target.export_romfs(van_copy)
            with self.assertRaises(ValueError):
                s_van_target.export_project(van_copy)
            self.assertEqual(ic._sha256_bytes((van_copy / "GameData" / "Item.bin").read_bytes()), van_item_sha)

            # P2.1 + P2.2 + P2.5 + P2.6 on clean vanilla baseline + synthetic mod
            synth_van = t / "synth_van"
            (synth_van / "GameData").mkdir(parents=True)
            (synth_van / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", synth_van / "GameData" / "Item.bin")
            shutil.copy2(CNZH / "Item.msbt.zst", synth_van / "Msg" / "CNzh" / "Item.msbt.zst")

            # Prepare MSBT-only modified mod (Iron Sword Chinese name changed) for P2.6
            msbt_only_mod = t / "msbt_only_mod"
            (msbt_only_mod / "GameData").mkdir(parents=True)
            (msbt_only_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", msbt_only_mod / "GameData" / "Item.bin")
            mdoc = msbt.load_doc(str(CNZH / "Item.msbt.zst"))
            mdoc.set_text("MIID_IronSword", "精钢测试剑{0}")
            msbt.save_doc(mdoc, str(msbt_only_mod / "Msg" / "CNzh" / "Item.msbt.zst"))

            s_msbt = ic.ItemConfigSession(synth_van, msbt_only_mod)
            iron_sword_idx = next(i for i, r in enumerate(s_msbt.items_table().rows) if r.key == "IID_鉄の剣")
            st_iron = s_msbt.row_status(iron_sword_idx)
            self.assertEqual(st_iron.origin_status, "mod_modified")
            self.assertEqual(st_iron.zh_name, "精钢测试剑{0}")

            import contextlib
            import io
            cli_buf = io.StringIO()
            with contextlib.redirect_stdout(cli_buf):
                rc_cli = mod_tool.main(["item-list", str(synth_van), "--mod", str(msbt_only_mod), "--only-mod"])
            self.assertEqual(rc_cli, 0)
            self.assertIn("IID_鉄の剣", cli_buf.getvalue())

            # P2.5: Failed shop validation must not mutate price or item_dirty
            shop_grp = s_msbt.shops_table().groups[0]
            orig_shop_vals = copy.deepcopy(shop_grp.rows[0].values)
            self.assertFalse(s_msbt._item_dirty)
            with self.assertRaises(ValueError):
                s_msbt.update_shop_row(
                    shop_grp.name,
                    0,
                    {"値段": 9999, "交換対象": "IID_鉄の剣, IID_鋼の剣", "交換個数": "1"},
                )
            self.assertEqual(shop_grp.rows[0].values, orig_shop_vals)
            self.assertFalse(s_msbt._item_dirty)

            # P2.1: Re-exporting after revert must remove stale Item.bin.patch.json
            s_reexp = ic.ItemConfigSession(synth_van)
            w_idx = next(i for i, r in enumerate(s_reexp.items_table().rows) if r.key == "IID_木製の剣")
            orig_w_pow = s_reexp.items_table().rows[w_idx].values["威力"]
            s_reexp.update_item_row(w_idx, {"威力": orig_w_pow + 5})
            reexp_proj = t / "reexp_proj"
            reexp_rom = t / "reexp_rom"
            man1 = s_reexp.export_project(reexp_proj)
            self.assertEqual(man1["gamedata_patches"], ["Item.bin"])
            self.assertTrue((reexp_proj / "patches" / "gamedata" / "Item.bin.patch.json").is_file())
            s_reexp.revert_item_row(w_idx)
            man2 = s_reexp.export_project(reexp_proj)
            self.assertEqual(man2["gamedata_patches"], [])
            self.assertFalse((reexp_proj / "patches" / "gamedata" / "Item.bin.patch.json").exists())
            mp.build_mod(synth_van, reexp_proj, reexp_rom)
            self.assertFalse((reexp_rom / "GameData" / "Item.bin").exists())

            # P2.2: Help template {0} -> {1} (alone and with trailing text) roundtrips through export_project -> build_mod
            wood2_idx = next(i for i, r in enumerate(s_reexp.items_table().rows) if r.key == "IID_木製の剣＋６")
            wood2_h_lbl = str(s_reexp.items_table().rows[wood2_idx].values["ヘルプ"])
            van_tmpl = s_reexp.msg_text(wood2_h_lbl)
            self.assertIn("{0}", van_tmpl)
            only_arg_tmpl = van_tmpl.replace("{0}", "{1}")
            s_reexp.set_msg_text(wood2_h_lbl, only_arg_tmpl)
            arg_proj = t / "arg_proj"
            arg_rom = t / "arg_rom"
            arg_man = s_reexp.export_project(arg_proj)
            self.assertIn("CNzh/Item.msbt.zst", arg_man["msg_patches"])
            mp.build_mod(synth_van, arg_proj, arg_rom)
            rebuilt_doc = msbt.load_doc(str(arg_rom / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(ic._decode_arg_text(rebuilt_doc, wood2_h_lbl), only_arg_tmpl)
            self.assertIn(b"\x0e\x01\x00\x01\x00\x00\x00", rebuilt_doc.txt_entries[rebuilt_doc.labels[wood2_h_lbl]])

            # Also verify combined text + argument edit does not truncate at placeholder
            full_tmpl = van_tmpl.replace("{0}", "{1}") + "（参数保留测试）"
            s_reexp.set_msg_text(wood2_h_lbl, full_tmpl)
            s_reexp.export_project(arg_proj)
            mp.build_mod(synth_van, arg_proj, arg_rom)
            rebuilt_doc2 = msbt.load_doc(str(arg_rom / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(ic._decode_arg_text(rebuilt_doc2, wood2_h_lbl), full_tmpl)

        # P2.4: Reload / directory-switch prompt preserves unsaved changes if user declines
        import tkinter as tk
        from mod_viewer import ModViewerApp
        try:
            app = ModViewerApp(vanilla_dir=ROOT, mod_dir=mymod_dir, initial_mode="item_edit")
        except tk.TclError:
            # Skip GUI confirmation subcheck only if Tk display is unavailable
            return
        app.withdraw()
        try:
            ed = app._item_editor
            self.assertIsNotNone(ed)
            w_idx = next(i for i, r in enumerate(ed.session.items_table().rows) if r.key == "IID_木製の剣")
            ed.session.update_item_row(w_idx, {"威力": 77})
            self.assertTrue(ed.has_unsaved_changes())
            with mock.patch("mod_viewer.messagebox.askyesno", return_value=False) as ask_mock:
                app._reload()
                ask_mock.assert_called_once()
            self.assertEqual(ed.session.items_table().rows[w_idx].values["威力"], 77)
            with mock.patch("mod_viewer.messagebox.askyesno", return_value=False) as ask_mock2:
                self.assertFalse(app.set_mod_dir(mymod_dir))
                ask_mock2.assert_called_once()
            self.assertEqual(ed.session.items_table().rows[w_idx].values["威力"], 77)
            with mock.patch("mod_viewer.messagebox.askyesno", return_value=True) as ask_mock3:
                app._reload()
                ask_mock3.assert_called_once()
            self.assertNotEqual(ed.session.items_table().rows[w_idx].values["威力"], 77)
        finally:
            app.destroy()

    def test_round2_p1_p2_case_identity_preserve_existing_base_hash_rollback_and_msbt(self):
        import os
        import shutil
        from unittest import mock
        import item_config as ic

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Item.bin").is_file():
            self.skipTest("myMod 我画猪猪-主Mod not present")
        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Person.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-2 P1.1: Case-variant path to vanilla baseline must be blocked via fs identity
            van_upper = t / "Vanilla"
            (van_upper / "GameData").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", van_upper / "GameData" / "Item.bin")
            van_lower = t / "vanilla"
            van_item_sha = ic._sha256_bytes((van_upper / "GameData" / "Item.bin").read_bytes())
            if van_lower.exists() and os.path.samefile(van_upper, van_lower):
                s_case = ic.ItemConfigSession(van_upper, van_lower)
                s_case.update_item_row(0, {"威力": 88})
                with self.assertRaises(ValueError):
                    s_case.save_to_mod_dir()
                with self.assertRaises(ValueError):
                    s_case.save_to_mod_dir(van_lower / "gamedata")
                with self.assertRaises(ValueError):
                    s_case.export_romfs(van_lower)
                with self.assertRaises(ValueError):
                    s_case.export_project(van_lower)
                self.assertEqual(
                    ic._sha256_bytes((van_upper / "GameData" / "Item.bin").read_bytes()),
                    van_item_sha,
                )

            # Round-2 P1.2: First export from vanilla session into existing romfs must NOT delete pre-existing files
            existing_rom = t / "existing_romfs"
            (existing_rom / "GameData").mkdir(parents=True)
            (existing_rom / "Msg" / "CNzh").mkdir(parents=True)
            (existing_rom / "GameData" / "Legion.bin").write_bytes(b"PREEXISTING_LEGION")
            (existing_rom / "GameData" / "Skill.bin").write_bytes(b"PREEXISTING_SKILL")
            (existing_rom / "Msg" / "CNzh" / "Item.msbt.zst").write_bytes(b"PREEXISTING_MSG")

            s_van = ic.ItemConfigSession(ROOT)
            s_van.export_romfs(existing_rom)
            self.assertEqual((existing_rom / "GameData" / "Legion.bin").read_bytes(), b"PREEXISTING_LEGION")
            self.assertEqual((existing_rom / "GameData" / "Skill.bin").read_bytes(), b"PREEXISTING_SKILL")
            self.assertEqual((existing_rom / "Msg" / "CNzh" / "Item.msbt.zst").read_bytes(), b"PREEXISTING_MSG")

            # Meanwhile, a file exported BY THIS SESSION and then reverted IS cleaned up on re-export
            own_rom = t / "own_romfs"
            leg_row = s_van.cur_legion_bf.table("軍団兵").rows[0]
            orig_leg_hp = leg_row.values["HP"]
            s_van.update_legion_row(leg_row.key, {"HP": orig_leg_hp + 5})
            s_van.export_romfs(own_rom)
            self.assertTrue((own_rom / "GameData" / "Legion.bin").is_file())
            s_van.update_legion_row(leg_row.key, {"HP": orig_leg_hp})
            s_van.export_romfs(own_rom)
            self.assertFalse((own_rom / "GameData" / "Legion.bin").exists())

            # Round-2 P2.1: Mismatched G0 vanilla baseline hash must be rejected before touching mod files
            wrong_van = t / "wrong_van"
            (wrong_van / "GameData").mkdir(parents=True)
            wrong_bf = gb.read_bin(GAMEDATA / "Item.bin")
            w_row = next(r for r in wrong_bf.table("アイテム").rows if r.key == "IID_木製の剣")
            w_row.values["威力"] = 7
            (wrong_van / "GameData" / "Item.bin").write_bytes(gb.write_bin(wrong_bf))

            g0_copy = t / "g0_wrong_base"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = g0_copy / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)
            orig_mod_item_sha = ic._sha256_bytes((g0_copy / "g0-data" / "GameData" / "Item.bin").read_bytes())
            orig_mod_plan_sha = ic._sha256_bytes((g0_copy / "g0-data" / "GameData" / "Item.bin.plan").read_bytes())

            s_wrong = ic.ItemConfigSession(wrong_van, g0_copy)
            w_idx = next(i for i, r in enumerate(s_wrong.items_table().rows) if r.key == "IID_木製の剣")
            s_wrong.update_item_row(w_idx, {"威力": 7})
            with self.assertRaises(ValueError) as ctx:
                s_wrong.save_to_mod_dir()
            self.assertIn("resources.bin", str(ctx.exception))
            self.assertEqual(
                ic._sha256_bytes((g0_copy / "g0-data" / "GameData" / "Item.bin").read_bytes()),
                orig_mod_item_sha,
            )
            self.assertEqual(
                ic._sha256_bytes((g0_copy / "g0-data" / "GameData" / "Item.bin.plan").read_bytes()),
                orig_mod_plan_sha,
            )

            # Round-2 P2.2: Mid-write failure rollback must remove newly created files & leave no .tmp/.bak behind
            fresh_target = t / "fresh_romfs_target"
            fresh_target.mkdir()
            s_rb = ic.ItemConfigSession(ROOT)
            w_idx2 = next(i for i, r in enumerate(s_rb.items_table().rows) if r.key == "IID_木製の剣")
            s_rb.update_item_row(w_idx2, {"威力": 5})
            skill_row = s_rb.cur_skill_bf.table("スキル").rows[0]
            s_rb.update_skill_row(skill_row.key, {"物攻": int(skill_row.values.get("物攻", 0)) + 1})

            real_replace = os.replace
            call_count = {"n": 0}

            def flaky_replace(src, dst):
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise OSError("simulated failure on second file")
                return real_replace(src, dst)

            with mock.patch("item_config.os.replace", side_effect=flaky_replace):
                with self.assertRaises(OSError):
                    s_rb.save_to_mod_dir(fresh_target)
            self.assertFalse((fresh_target / "GameData" / "Item.bin").exists())
            self.assertFalse((fresh_target / "GameData" / "Skill.bin").exists())
            self.assertEqual(list(fresh_target.rglob("*.tmp-*")), [])
            self.assertEqual(list(fresh_target.rglob("*.bak*")), [])

            # Round-2 P2.3: Exporting into an existing patch project preserves unrelated manifest entries & files
            existing_proj = t / "existing_proj"
            (existing_proj / "patches" / "gamedata").mkdir(parents=True)
            (existing_proj / "patches" / "gamedata" / "Skill.bin.patch.json").write_text('{"keep": true}', encoding="utf-8")
            (existing_proj / "mod.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "name": "existing-map-mod",
                        "gamedata_patches": ["Dispos/SC11_07.bin", "Skill.bin"],
                        "terrain_patches": ["Tr005.txt"],
                        "msg_patches": ["CNzh/Person.msbt.zst"],
                        "asset_files_count": 4,
                        "custom_meta": "keep",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            s_merge_proj = ic.ItemConfigSession(ROOT)
            w_idx3 = next(i for i, r in enumerate(s_merge_proj.items_table().rows) if r.key == "IID_木製の剣")
            s_merge_proj.update_item_row(w_idx3, {"威力": 6})
            merged_man = s_merge_proj.export_project(existing_proj)
            self.assertEqual(merged_man["name"], "existing-map-mod")
            self.assertEqual(merged_man["terrain_patches"], ["Tr005.txt"])
            self.assertEqual(merged_man["asset_files_count"], 4)
            self.assertEqual(merged_man["custom_meta"], "keep")
            self.assertEqual(merged_man["gamedata_patches"], ["Dispos/SC11_07.bin", "Skill.bin", "Item.bin"])
            self.assertEqual(merged_man["msg_patches"], ["CNzh/Person.msbt.zst"])
            self.assertEqual(
                (existing_proj / "patches" / "gamedata" / "Skill.bin.patch.json").read_text(encoding="utf-8"),
                '{"keep": true}',
            )

            # Round-2 P2.4: Generic MSBT patches keep literal `{0}` without control-tag encoding
            gen_proj = t / "gen_msbt_proj"
            gen_rom = t / "gen_msbt_rom"
            p_patch = gen_proj / "patches" / "msg" / "CNzh" / "Person.msbt.zst.json"
            p_patch.parent.mkdir(parents=True)
            p_patch.write_text(
                json.dumps({"added": {"MPID_LiteralBrace": "测试角色{0}后缀"}}, ensure_ascii=False),
                encoding="utf-8",
            )
            mp.build_mod(ROOT, gen_proj, gen_rom)
            rebuilt_person = msbt.read(str(gen_rom / "Msg" / "CNzh" / "Person.msbt.zst"))
            self.assertEqual(rebuilt_person["MPID_LiteralBrace"], "测试角色{0}后缀")
            p_doc = msbt.load_doc(str(gen_rom / "Msg" / "CNzh" / "Person.msbt.zst"))
            self.assertNotIn(b"\x0e", p_doc.txt_entries[p_doc.labels["MPID_LiteralBrace"]])

    def test_round3_p1_p2_p3_concurrent_hash_hardlink_restart_paths_manifest_and_backup(self):
        import os
        import shutil
        import struct
        from unittest import mock
        import item_config as ic

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Item.bin").is_file():
            self.skipTest("myMod 我画猪猪-主Mod not present")
        if not (GAMEDATA / "Item.bin").is_file() or not (GAMEDATA / "Skill.bin").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-3 P1.1: Session A reverting & re-exporting must NOT delete Session B's newer patch or RomFS file
            proj_ab = t / "proj_ab"
            rom_a_base = t / "rom_a_base"
            sess_a = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_木製の剣")
            sess_a.update_item_row(w_idx, {"威力": 5})
            sess_a.export_project(proj_ab)
            mp.build_mod(ROOT, proj_ab, rom_a_base)

            sess_b = ic.ItemConfigSession(ROOT, rom_a_base)
            sess_b.update_item_row(w_idx, {"威力": 9})
            sess_b.export_project(proj_ab)
            b_patch_text = (proj_ab / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8")

            sess_a.revert_item_row(w_idx)
            man_a2 = sess_a.export_project(proj_ab)
            self.assertIn("Item.bin", man_a2["gamedata_patches"])
            self.assertEqual(
                (proj_ab / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"),
                b_patch_text,
            )

            # Same check for RomFS Legion.bin
            rom_ab = t / "rom_ab"
            leg_key = sess_a.cur_legion_bf.table("軍団兵").rows[0].key
            orig_leg_hp = sess_a.cur_legion_bf.table("軍団兵").rows[0].values["HP"]
            sess_a.update_legion_row(leg_key, {"HP": orig_leg_hp + 3})
            sess_a.export_romfs(rom_ab)
            sess_b_rom = ic.ItemConfigSession(ROOT)
            sess_b_rom.update_legion_row(leg_key, {"HP": orig_leg_hp + 8})
            sess_b_rom.export_romfs(rom_ab)
            b_legion_sha = ic._sha256_bytes((rom_ab / "GameData" / "Legion.bin").read_bytes())
            sess_a.update_legion_row(leg_key, {"HP": orig_leg_hp})
            sess_a.export_romfs(rom_ab)
            self.assertTrue((rom_ab / "GameData" / "Legion.bin").is_file())
            self.assertEqual(ic._sha256_bytes((rom_ab / "GameData" / "Legion.bin").read_bytes()), b_legion_sha)

            # Round-3 P1.2: Hardlinked Skill.bin in export target must be blocked before modifying vanilla
            van_hl = t / "van_hl"
            (van_hl / "GameData").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", van_hl / "GameData" / "Item.bin")
            shutil.copy2(GAMEDATA / "Skill.bin", van_hl / "GameData" / "Skill.bin")
            orig_van_skill_sha = ic._sha256_bytes((van_hl / "GameData" / "Skill.bin").read_bytes())

            hl_rom = t / "hl_romfs"
            (hl_rom / "GameData").mkdir(parents=True)
            os.link(van_hl / "GameData" / "Skill.bin", hl_rom / "GameData" / "Skill.bin")

            s_hl = ic.ItemConfigSession(van_hl)
            sk0 = s_hl.cur_skill_bf.table("スキル").rows[0]
            s_hl.update_skill_row(sk0.key, {"物攻": int(sk0.values.get("物攻", 0)) + 9})
            with self.assertRaises(ValueError):
                s_hl.export_romfs(hl_rom)
            self.assertEqual(ic._sha256_bytes((van_hl / "GameData" / "Skill.bin").read_bytes()), orig_van_skill_sha)

            # Round-3 P2.1: Reopening built RomFS in a fresh session, reverting to vanilla, and re-exporting removes patch
            proj_reload = t / "proj_reload"
            built_rom1 = t / "built_rom1"
            built_rom2 = t / "built_rom2"
            s1 = ic.ItemConfigSession(ROOT)
            s1.update_item_row(w_idx, {"威力": 7})
            m1 = s1.export_project(proj_reload)
            self.assertIn("Item.bin", m1["gamedata_patches"])
            mp.build_mod(ROOT, proj_reload, built_rom1)

            s2 = ic.ItemConfigSession(ROOT, built_rom1)
            self.assertEqual(s2.items_table().rows[w_idx].values["威力"], 7)
            s2.revert_item_row(w_idx, to_vanilla=True)
            self.assertEqual(s2.items_table().rows[w_idx].values["威力"], 2)
            m2 = s2.export_project(proj_reload)
            self.assertEqual(m2["gamedata_patches"], [])
            self.assertFalse((proj_reload / "patches" / "gamedata" / "Item.bin.patch.json").exists())
            mp.build_mod(ROOT, proj_reload, built_rom2)
            self.assertFalse((built_rom2 / "GameData" / "Item.bin").exists())

            # Round-3 P2.2: G0 resources.bin specifying a different plan path must be rejected before saving
            g0_custom = t / "g0_custom_plan_path"
            for sub in ("g0-data/GameData/Item.bin", "g0-data/GameData/Item.bin.plan",
                        "g0-data/resources.bin", "resource-manifest.json"):
                dst = g0_custom / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)

            # Rewrite resources.bin so GameData/Item.bin points to a custom plan path
            raw_res = (g0_custom / "g0-data" / "resources.bin").read_bytes()
            cnt = struct.unpack_from("<I", raw_res, 8)[0]
            rebuilt_res = bytearray(raw_res[:12])
            at = 12
            for _ in range(cnt):
                hdr = raw_res[at:at + 8]
                at += 8
                strs = []
                for _i in range(3):
                    sz = struct.unpack_from("<I", raw_res, at)[0]
                    at += 4
                    strs.append(raw_res[at:at + sz].decode("utf-8"))
                    at += sz
                hashes = raw_res[at:at + 64]
                at += 64
                if strs[0] == "GameData/Item.bin":
                    strs[2] = "g0-data/GameData/Item.custom.plan"
                rebuilt_res.extend(hdr)
                for s_val in strs:
                    sb = s_val.encode("utf-8")
                    rebuilt_res.extend(struct.pack("<I", len(sb)) + sb)
                rebuilt_res.extend(hashes)
            (g0_custom / "g0-data" / "resources.bin").write_bytes(bytes(rebuilt_res))

            orig_custom_item_sha = ic._sha256_bytes((g0_custom / "g0-data" / "GameData" / "Item.bin").read_bytes())
            s_custom = ic.ItemConfigSession(ROOT, g0_custom)
            s_custom.update_item_row(w_idx, {"威力": 9})
            with self.assertRaises(ValueError) as ctx_path:
                s_custom.save_to_mod_dir()
            self.assertIn("Item.custom.plan", str(ctx_path.exception))
            self.assertEqual(
                ic._sha256_bytes((g0_custom / "g0-data" / "GameData" / "Item.bin").read_bytes()),
                orig_custom_item_sha,
            )

            # Round-3 P2.3: Invalid mod.json (null list or corrupt JSON) must fail BEFORE touching existing patches
            bad_null_proj = t / "bad_null_proj"
            (bad_null_proj / "patches" / "gamedata").mkdir(parents=True)
            (bad_null_proj / "patches" / "gamedata" / "Item.bin.patch.json").write_text('{"old": 1}', encoding="utf-8")
            (bad_null_proj / "mod.json").write_text(json.dumps({"gamedata_patches": None}), encoding="utf-8")
            s_p23 = ic.ItemConfigSession(ROOT)
            s_p23.update_item_row(w_idx, {"威力": 8})
            with self.assertRaises(ValueError):
                s_p23.export_project(bad_null_proj)
            self.assertEqual(
                (bad_null_proj / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"),
                '{"old": 1}',
            )

            bad_json_proj = t / "bad_json_proj"
            (bad_json_proj / "patches" / "gamedata").mkdir(parents=True)
            (bad_json_proj / "patches" / "gamedata" / "Item.bin.patch.json").write_text('{"old": 2}', encoding="utf-8")
            (bad_json_proj / "mod.json").write_text("{corrupt json", encoding="utf-8")
            with self.assertRaises(ValueError):
                s_p23.export_project(bad_json_proj)
            self.assertEqual((bad_json_proj / "mod.json").read_text(encoding="utf-8"), "{corrupt json")
            self.assertEqual(
                (bad_json_proj / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"),
                '{"old": 2}',
            )

            # Round-3 P3: Interrupted backup copy must leave NO truncated .bak or .tmp file and restore original Item.bin
            bak_fail_dir = t / "bak_fail_mod"
            (bak_fail_dir / "GameData").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", bak_fail_dir / "GameData" / "Item.bin")
            shutil.copy2(GAMEDATA / "Skill.bin", bak_fail_dir / "GameData" / "Skill.bin")
            orig_bf_item_sha = ic._sha256_bytes((bak_fail_dir / "GameData" / "Item.bin").read_bytes())

            s_p3 = ic.ItemConfigSession(ROOT, bak_fail_dir)
            s_p3.update_item_row(w_idx, {"威力": 11})
            sk_r = s_p3.cur_skill_bf.table("スキル").rows[0]
            s_p3.update_skill_row(sk_r.key, {"物攻": int(sk_r.values.get("物攻", 0)) + 2})

            real_copy2 = shutil.copy2

            def interrupted_copy2(src, dst, *args, **kwargs):
                if "Skill.bin" in str(src):
                    Path(dst).write_bytes(b"TRUNCATED")
                    raise OSError("simulated disk full during backup copy")
                return real_copy2(src, dst, *args, **kwargs)

            with mock.patch("item_config.shutil.copy2", side_effect=interrupted_copy2):
                with self.assertRaises(OSError):
                    s_p3.save_to_mod_dir()
            self.assertEqual(
                ic._sha256_bytes((bak_fail_dir / "GameData" / "Item.bin").read_bytes()),
                orig_bf_item_sha,
            )
            self.assertEqual(list(bak_fail_dir.rglob("*.bak*")), [])
            self.assertEqual(list(bak_fail_dir.rglob("*.tmp-*")), [])

    def test_round4_p1_p2_double_undo_asset_hardlink_atomic_project_and_map_merge(self):
        import os
        import shutil
        from unittest import mock
        import item_config as ic

        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Person.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-4 P1.1(a): Session A reverting & exporting TWICE must NOT delete Session B's newer patch
            proj_ab = t / "proj_double_undo"
            rom_a7 = t / "rom_a7"
            sess_a = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_木製の剣")

            sess_a.update_item_row(w_idx, {"威力": 7})
            sess_a.export_project(proj_ab)
            mp.build_mod(ROOT, proj_ab, rom_a7)

            sess_b = ic.ItemConfigSession(ROOT, rom_a7)
            sess_b.update_item_row(w_idx, {"威力": 8})
            sess_b.export_project(proj_ab)
            b_patch = (proj_ab / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8")

            sess_a.revert_item_row(w_idx)
            man_a1 = sess_a.export_project(proj_ab)
            man_a2 = sess_a.export_project(proj_ab)
            self.assertIn("Item.bin", man_a1["gamedata_patches"])
            self.assertIn("Item.bin", man_a2["gamedata_patches"])
            self.assertEqual(
                (proj_ab / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"),
                b_patch,
            )

            # Round-4 P1.1(b): Reopening an OLDER RomFS (power=7) when project holds NEWER (power=8),
            # reverting to vanilla, and exporting twice must NOT delete power=8 patch
            old_proj = t / "old_proj"
            old_rom = t / "old_rom"
            s_old_src = ic.ItemConfigSession(ROOT)
            s_old_src.update_item_row(w_idx, {"威力": 7})
            s_old_src.export_project(old_proj)
            mp.build_mod(ROOT, old_proj, old_rom)

            s_reopen = ic.ItemConfigSession(ROOT, old_rom)
            s_reopen.revert_item_row(w_idx, to_vanilla=True)
            s_reopen.export_project(proj_ab)
            man_r2 = s_reopen.export_project(proj_ab)
            self.assertIn("Item.bin", man_r2["gamedata_patches"])
            self.assertEqual(
                (proj_ab / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"),
                b_patch,
            )

            # Round-4 P1.2: RomFS export with include_base_mod=True must block hardlinked Person.msbt.zst
            van_hl = t / "van_hl_msg"
            (van_hl / "GameData").mkdir(parents=True)
            (van_hl / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", van_hl / "GameData" / "Item.bin")
            shutil.copy2(CNZH / "Item.msbt.zst", van_hl / "CNzh" / "Item.msbt.zst")
            shutil.copy2(CNZH / "Person.msbt.zst", van_hl / "CNzh" / "Person.msbt.zst")
            orig_van_person_sha = ic._sha256_bytes((van_hl / "CNzh" / "Person.msbt.zst").read_bytes())

            mod_msg_copy = t / "mod_msg_copy"
            (mod_msg_copy / "GameData").mkdir(parents=True)
            (mod_msg_copy / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", mod_msg_copy / "GameData" / "Item.bin")
            pdoc = msbt.load_doc(str(CNZH / "Person.msbt.zst"))
            pdoc.set_text("MPID_HardlinkTest", "改写角色名")
            msbt.save_doc(pdoc, str(mod_msg_copy / "Msg" / "CNzh" / "Person.msbt.zst"))

            hl_out = t / "hl_out_romfs"
            (hl_out / "Msg" / "CNzh").mkdir(parents=True)
            os.link(van_hl / "CNzh" / "Person.msbt.zst", hl_out / "Msg" / "CNzh" / "Person.msbt.zst")

            s_hl_msg = ic.ItemConfigSession(van_hl, mod_msg_copy)
            with self.assertRaises(ValueError):
                s_hl_msg.export_romfs(hl_out, include_base_mod=True)
            self.assertEqual(
                ic._sha256_bytes((van_hl / "CNzh" / "Person.msbt.zst").read_bytes()),
                orig_van_person_sha,
            )

            # Round-4 P2.1: Simulated failure when committing mod.json rolls back Item.bin.patch.json too
            proj_atomic = t / "proj_atomic"
            s_at = ic.ItemConfigSession(ROOT)
            s_at.update_item_row(w_idx, {"威力": 7})
            s_at.export_project(proj_atomic)
            patch_v7 = (proj_atomic / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8")
            man_v7 = (proj_atomic / "mod.json").read_text(encoding="utf-8")

            s_at.update_item_row(w_idx, {"威力": 8})
            real_replace = os.replace

            def fail_on_manifest(src, dst):
                if Path(dst).name == "mod.json":
                    raise OSError("simulated failure writing mod.json")
                return real_replace(src, dst)

            with mock.patch("mod_project.os.replace", side_effect=fail_on_manifest):
                with self.assertRaises(OSError):
                    s_at.export_project(proj_atomic)
            self.assertEqual((proj_atomic / "patches" / "gamedata" / "Item.bin.patch.json").read_text(encoding="utf-8"), patch_v7)
            self.assertEqual((proj_atomic / "mod.json").read_text(encoding="utf-8"), man_v7)
            self.assertEqual(list(proj_atomic.rglob("*.tmp-*")), [])

            built_at = t / "built_atomic"
            mp.build_mod(ROOT, proj_atomic, built_at)
            rebuilt_at_bf = gb.read_bin(built_at / "GameData" / "Item.bin")
            self.assertEqual(rebuilt_at_bf.table("アイテム").rows[w_idx].values["威力"], 7)

            # Round-4 P2.2: MapConfigSession.export_project preserves ItemConfigSession's item_editor_exports
            if (GAMEDATA / "BattleField.bin").is_file() and (GAMEDATA / "Terrains" / "Tr005.txt").is_file():
                shared_proj = t / "shared_item_map_proj"
                s_item = ic.ItemConfigSession(ROOT)
                s_item.update_item_row(w_idx, {"威力": 7})
                s_item.export_project(shared_proj)

                m_sess = mc.MapConfigSession(ROOT)
                st = m_sess.stage_by_id("SC11_07")
                self.assertIsNotNone(st)
                m_sess.add_chest(st, 10, 14, "TID_宝箱_上")
                m_sess.apply_preset(["SC11_07"], level_delta=1, drop_mode="all")
                map_man = m_sess.export_project(shared_proj)
                self.assertIn("item_editor_exports", map_man)
                self.assertIn("Item.bin", map_man["gamedata_patches"])
                self.assertIn("Dispos/SC11_07.bin", map_man["gamedata_patches"])
                self.assertIn("Tr005.txt", map_man["terrain_patches"])

                built_shared1 = t / "built_shared1"
                mp.build_mod(ROOT, shared_proj, built_shared1)
                self.assertEqual(gb.read_bin(built_shared1 / "GameData" / "Item.bin").table("アイテム").rows[w_idx].values["威力"], 7)

                # Reopen ItemConfigSession from built_shared1, revert to vanilla 2, and re-export -> removes Item.bin patch
                s_item2 = ic.ItemConfigSession(ROOT, built_shared1)
                s_item2.revert_item_row(w_idx, to_vanilla=True)
                man_after_undo = s_item2.export_project(shared_proj)
                self.assertNotIn("Item.bin", man_after_undo["gamedata_patches"])
                self.assertIn("Dispos/SC11_07.bin", man_after_undo["gamedata_patches"])
                self.assertFalse((shared_proj / "patches" / "gamedata" / "Item.bin.patch.json").exists())

                built_shared2 = t / "built_shared2"
                mp.build_mod(ROOT, shared_proj, built_shared2)
                self.assertFalse((built_shared2 / "GameData" / "Item.bin").exists())
                self.assertTrue((built_shared2 / "GameData" / "Dispos" / "SC11_07.bin").is_file())

    def test_round5_p1_p2_p3_partial_undo_concurrent_map_item_msbt_reorder_and_symlink_rollback(self):
        import os
        import threading
        from unittest import mock
        import item_config as ic

        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Item.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-5 P1: Partial undo by Session A MUST NOT overwrite Session B's newer patch
            proj_partial = t / "proj_partial_undo"
            rom_partial_a = t / "rom_partial_a"
            rom_partial_built = t / "rom_partial_built"
            sess_a = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_木製の剣")
            iron_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_鉄の剣")
            w6_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_木製の剣＋６")

            sess_a.update_item_row(w_idx, {"威力": 10})
            sess_a.update_item_row(iron_idx, {"威力": 18})
            sess_a.export_project(proj_partial)
            mp.build_mod(ROOT, proj_partial, rom_partial_a)

            # Session B loads A's output and sets Wooden Sword +6 power to 33
            sess_b = ic.ItemConfigSession(ROOT, rom_partial_a)
            sess_b.update_item_row(w6_idx, {"威力": 33})
            sess_b.export_project(proj_partial)

            # Session A reverts ONLY wooden sword (leaving iron sword still modified) -> must be rejected
            sess_a.revert_item_row(w_idx)
            with self.assertRaises(ValueError):
                sess_a.export_project(proj_partial)
            mp.build_mod(ROOT, proj_partial, rom_partial_built)
            rebuilt = gb.read_bin(rom_partial_built / "GameData" / "Item.bin")
            self.assertEqual(rebuilt.table("アイテム").rows[w6_idx].values["威力"], 33)

            # Round-5 P2 #1: Concurrent Map + Item export serializes cleanly & preserves all manifest fields
            if (GAMEDATA / "BattleField.bin").is_file() and (GAMEDATA / "Terrains" / "Tr005.txt").is_file():
                conc_proj = t / "proj_concurrent"
                conc_proj.mkdir(parents=True)
                s_item = ic.ItemConfigSession(ROOT)
                s_item.update_item_row(w_idx, {"威力": 6})
                s_map = mc.MapConfigSession(ROOT)
                st = s_map.stage_by_id("SC11_07")
                self.assertIsNotNone(st)
                s_map.add_chest(st, 10, 14, "TID_宝箱_上")
                s_map.apply_preset(["SC11_07"], level_delta=1, drop_mode="all")

                barrier = threading.Barrier(2)
                errs: list[Exception] = []

                def run_item() -> None:
                    try:
                        barrier.wait()
                        s_item.export_project(conc_proj)
                    except Exception as exc:
                        errs.append(exc)

                def run_map() -> None:
                    try:
                        barrier.wait()
                        s_map.export_project(conc_proj)
                    except Exception as exc:
                        errs.append(exc)

                th1 = threading.Thread(target=run_item)
                th2 = threading.Thread(target=run_map)
                th1.start()
                th2.start()
                th1.join(timeout=30)
                th2.join(timeout=30)
                self.assertEqual(errs, [])
                final_man = json.loads((conc_proj / "mod.json").read_text(encoding="utf-8"))
                self.assertIn("Item.bin", final_man["gamedata_patches"])
                self.assertIn("Dispos/SC11_07.bin", final_man["gamedata_patches"])
                self.assertIn("Tr005.txt", final_man["terrain_patches"])
                self.assertIn("item_editor_exports", final_man)

                # Also test CAS conflict detection if manifest changed between read and commit
                with self.assertRaises(ValueError):
                    mp.atomic_commit_files(
                        [(conc_proj / "mod.json", b"{}")],
                        expected_originals={conc_proj / "mod.json": b"stale"},
                    )

            # Round-5 P2 #2: Multi-label MSBT additions reordered by LBL1 buckets clean up properly after reopen
            proj_msbt = t / "proj_msbt_reorder"
            rom_msbt1 = t / "rom_msbt1"
            rom_msbt2 = t / "rom_msbt2"
            s_m1 = ic.ItemConfigSession(ROOT)
            new_labels = {
                "MIID_Z_OrderTest": "顺位测试Z",
                "MIID_A_OrderTest": "顺位测试A",
                "MIID_M_OrderTest": "顺位测试M",
                "MIID_0_OrderTest": "顺位测试0",
            }
            for k, v in new_labels.items():
                s_m1.set_msg_text(k, v)
            m_man1 = s_m1.export_project(proj_msbt)
            self.assertEqual(m_man1["msg_patches"], ["CNzh/Item.msbt.zst"])
            mp.build_mod(ROOT, proj_msbt, rom_msbt1)

            s_m2 = ic.ItemConfigSession(ROOT, rom_msbt1)
            for k in new_labels:
                s_m2.item_msg_doc.remove_label(k)
            m_man2 = s_m2.export_project(proj_msbt)
            self.assertEqual(m_man2["msg_patches"], [])
            self.assertFalse((proj_msbt / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").exists())
            mp.build_mod(ROOT, proj_msbt, rom_msbt2)
            self.assertFalse((rom_msbt2 / "Msg" / "CNzh" / "Item.msbt.zst").exists())

            # Round-5 P3: Rollback restores an existing symlink as an actual symlink (not a regular file)
            sym_dir = t / "sym_rollback"
            sym_dir.mkdir()
            target_file = t / "symlink_target.json"
            target_file.write_text('{"target": 7}', encoding="utf-8")
            link_path = sym_dir / "Item.bin.patch.json"
            os.symlink(target_file, link_path)
            man_p = sym_dir / "mod.json"
            man_p.write_text('{"schema": 1}', encoding="utf-8")

            real_replace = os.replace

            def fail_on_second(src, dst):
                if Path(dst).name == "mod.json":
                    raise OSError("simulated failure after symlink replacement")
                return real_replace(src, dst)

            with mock.patch("mod_project.os.replace", side_effect=fail_on_second):
                with self.assertRaises(OSError):
                    mp.atomic_commit_files([(link_path, b'{"new": 8}'), (man_p, b'{"schema": 2}')])
            self.assertTrue(link_path.is_symlink())
            self.assertEqual(os.readlink(link_path), str(target_file))
            self.assertEqual(target_file.read_text(encoding="utf-8"), '{"target": 7}')
            self.assertEqual(man_p.read_text(encoding="utf-8"), '{"schema": 1}')

    def test_round6_p1_p2_deleted_patch_case_lock_extract_takeover_and_gui_error(self):
        import os
        import shutil
        import threading
        import tkinter as tk
        from unittest import mock
        import item_config as ic
        from item_config_ui import ItemConfigEditorFrame
        from map_config_ui import MapConfigEditorFrame
        from mod_viewer import PALETTE

        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Item.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-6 P1: Old session A AND stale reopened session C MUST NOT recreate patch deleted by B
            proj_del = t / "proj_deleted"
            rom_a1 = t / "rom_a1"
            rom_final = t / "rom_final"
            sess_a = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_木製の剣")
            iron_idx = next(i for i, r in enumerate(sess_a.items_table().rows) if r.key == "IID_鉄の剣")

            sess_a.update_item_row(w_idx, {"威力": 10})
            sess_a.update_item_row(iron_idx, {"威力": 20})
            sess_a.export_project(proj_del)
            mp.build_mod(ROOT, proj_del, rom_a1)

            # Session B loads A's output, reverts BOTH items to vanilla, and deletes the patch
            sess_b = ic.ItemConfigSession(ROOT, rom_a1)
            sess_b.revert_item_row(w_idx, to_vanilla=True)
            sess_b.revert_item_row(iron_idx, to_vanilla=True)
            man_b = sess_b.export_project(proj_del)
            self.assertEqual(man_b["gamedata_patches"], [])
            self.assertFalse((proj_del / "patches" / "gamedata" / "Item.bin.patch.json").exists())

            # Session A (still holding iron=20) reverts only wooden sword and tries exporting -> MUST fail
            sess_a.revert_item_row(w_idx)
            with self.assertRaises(ValueError):
                sess_a.export_project(proj_del)
            self.assertFalse((proj_del / "patches" / "gamedata" / "Item.bin.patch.json").exists())

            # Stale reopened Session C (from rom_a1) reverts only wooden sword and tries exporting -> MUST fail too
            sess_c = ic.ItemConfigSession(ROOT, rom_a1)
            sess_c.revert_item_row(w_idx, to_vanilla=True)
            with self.assertRaises(ValueError):
                sess_c.export_project(proj_del)
            self.assertFalse((proj_del / "patches" / "gamedata" / "Item.bin.patch.json").exists())

            mp.build_mod(ROOT, proj_del, rom_final)
            self.assertFalse((rom_final / "GameData" / "Item.bin").exists())

            # Meanwhile, Session B (which deleted the patch) CAN intentionally make a fresh edit and export
            sess_b.update_item_row(w_idx, {"威力": 4})
            man_b2 = sess_b.export_project(proj_del)
            self.assertEqual(man_b2["gamedata_patches"], ["Item.bin"])

            # Round-6 P2 #1: Case-variant project paths share the same filesystem lock key & serialize cleanly
            if (GAMEDATA / "BattleField.bin").is_file() and (GAMEDATA / "Terrains" / "Tr005.txt").is_file():
                upper_dir = t / "SharedProject"
                lower_dir = t / "sharedproject"
                upper_dir.mkdir()
                self.assertEqual(mp._canonical_project_lock_key(upper_dir), mp._canonical_project_lock_key(lower_dir))

                s_item = ic.ItemConfigSession(ROOT)
                s_item.update_item_row(w_idx, {"威力": 6})
                s_map = mc.MapConfigSession(ROOT)
                st = s_map.stage_by_id("SC11_07")
                self.assertIsNotNone(st)
                s_map.add_chest(st, 10, 14, "TID_宝箱_上")
                s_map.apply_preset(["SC11_07"], level_delta=1, drop_mode="all")

                barrier = threading.Barrier(2)
                errs: list[Exception] = []

                def run_item_upper() -> None:
                    try:
                        barrier.wait()
                        s_item.export_project(upper_dir)
                    except Exception as exc:
                        errs.append(exc)

                def run_map_lower() -> None:
                    try:
                        barrier.wait()
                        s_map.export_project(lower_dir)
                    except Exception as exc:
                        errs.append(exc)

                th1 = threading.Thread(target=run_item_upper)
                th2 = threading.Thread(target=run_map_lower)
                th1.start()
                th2.start()
                th1.join(timeout=30)
                th2.join(timeout=30)
                self.assertEqual(errs, [])
                case_man = json.loads((upper_dir / "mod.json").read_text(encoding="utf-8"))
                self.assertIn("Item.bin", case_man["gamedata_patches"])
                self.assertIn("Dispos/SC11_07.bin", case_man["gamedata_patches"])
                self.assertIn("Tr005.txt", case_man["terrain_patches"])

            # Round-6 P2 #2: Project created by extract_mod_project allows safe item-editor writeback
            src_mod = t / "extracted_src_mod"
            (src_mod / "GameData").mkdir(parents=True)
            (src_mod / "Msg" / "CNzh").mkdir(parents=True)
            mod_ibf = gb.read_bin(GAMEDATA / "Item.bin")
            mod_ibf.table("アイテム").rows[w_idx].values["威力"] = 6
            (src_mod / "GameData" / "Item.bin").write_bytes(gb.write_bin(mod_ibf))
            ext_proj = t / "extracted_proj"
            ext_man = mp.extract_mod_project(ROOT, src_mod, ext_proj)
            self.assertNotIn("item_editor_exports", ext_man)

            s_ext = ic.ItemConfigSession(ROOT, src_mod)
            s_ext.update_item_row(w_idx, {"威力": 8})
            ext_man2 = s_ext.export_project(ext_proj)
            self.assertIn("Item.bin", ext_man2["gamedata_patches"])
            self.assertIn("item_editor_exports", ext_man2)
            ext_built = t / "extracted_built"
            mp.build_mod(ROOT, ext_proj, ext_built)
            self.assertEqual(gb.read_bin(ext_built / "GameData" / "Item.bin").table("アイテム").rows[w_idx].values["威力"], 8)

            # Round-6 P2 #3: GUI _export_project catches conflicts and displays messagebox.showerror
            try:
                root = tk.Tk()
            except tk.TclError:
                return
            root.withdraw()
            try:
                it_frame = ItemConfigEditorFrame(root, PALETTE, lambda _s: None)
                it_frame.load_session(ROOT)
                with mock.patch("item_config_ui.filedialog.askdirectory", return_value=str(t / "ui_err_proj")), \
                     mock.patch.object(it_frame.session, "export_project", side_effect=ValueError("模拟物品导出冲突")), \
                     mock.patch("item_config_ui.messagebox.showerror") as err_box:
                    it_frame._export_project()
                    err_box.assert_called_once()
                    self.assertIn("模拟物品导出冲突", err_box.call_args[0][1])

                map_frame = MapConfigEditorFrame(root, PALETTE, lambda _s: None)
                map_frame.load_session(ROOT)
                with mock.patch("map_config_ui.filedialog.askdirectory", return_value=str(t / "ui_err_proj")), \
                     mock.patch.object(map_frame.session, "export_project", side_effect=ValueError("模拟地图导出冲突")), \
                     mock.patch("map_config_ui.messagebox.showerror") as map_err_box:
                    map_frame._export_project()
                    map_err_box.assert_called_once()
                    self.assertIn("模拟地图导出冲突", map_err_box.call_args[0][1])
            finally:
                root.destroy()

    def test_round7_p1_p2_v1_v2_delete_v1_extract_msbt_edit_and_windows_lock(self):
        import errno
        import shutil
        import sys
        import types
        from unittest import mock
        import item_config as ic

        if not (GAMEDATA / "Item.bin").is_file() or not (CNZH / "Item.msbt.zst").is_file():
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-7 P1: V1 -> V2 -> delete -> reopen V1 must be blocked; deleter session CAN recreate
            proj = t / "proj_v1_v2_del"
            rom_v1 = t / "rom_v1"
            rom_v2 = t / "rom_v2"
            rom_after = t / "rom_after"

            s1 = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(s1.items_table().rows) if r.key == "IID_木製の剣")
            iron_idx = next(i for i, r in enumerate(s1.items_table().rows) if r.key == "IID_鉄の剣")
            s1.update_item_row(w_idx, {"威力": 10})
            s1.update_item_row(iron_idx, {"威力": 20})
            s1.export_project(proj)
            mp.build_mod(ROOT, proj, rom_v1)

            s2 = ic.ItemConfigSession(ROOT, rom_v1)
            s2.update_item_row(w_idx, {"威力": 12})
            s2.export_project(proj)
            mp.build_mod(ROOT, proj, rom_v2)

            s3 = ic.ItemConfigSession(ROOT, rom_v2)
            s3.revert_item_row(w_idx, to_vanilla=True)
            s3.revert_item_row(iron_idx, to_vanilla=True)
            man_del = s3.export_project(proj)
            self.assertEqual(man_del["gamedata_patches"], [])
            self.assertFalse((proj / "patches" / "gamedata" / "Item.bin.patch.json").exists())

            # Reopen V1, revert only wooden sword (leaving iron=20) -> MUST be blocked
            s_v1_stale = ic.ItemConfigSession(ROOT, rom_v1)
            s_v1_stale.revert_item_row(w_idx, to_vanilla=True)
            with self.assertRaises(ValueError):
                s_v1_stale.export_project(proj)
            self.assertFalse((proj / "patches" / "gamedata" / "Item.bin.patch.json").exists())
            mp.build_mod(ROOT, proj, rom_after)
            self.assertFalse((rom_after / "GameData" / "Item.bin").exists())

            # Meanwhile, s3 (which executed this deletion) CAN intentionally recreate a new edit
            s3.update_item_row(w_idx, {"威力": 4})
            man_s3_new = s3.export_project(proj)
            self.assertEqual(man_s3_new["gamedata_patches"], ["Item.bin"])
            rom_s3_new = t / "rom_s3_new"
            mp.build_mod(ROOT, proj, rom_s3_new)
            rebuilt_s3 = gb.read_bin(rom_s3_new / "GameData" / "Item.bin")
            self.assertEqual(rebuilt_s3.table("アイテム").rows[w_idx].values["威力"], 4)
            self.assertEqual(rebuilt_s3.table("アイテム").rows[iron_idx].values["威力"], 9)

            # And after another deletion, a pure vanilla session CAN export a fresh edit
            s4 = ic.ItemConfigSession(ROOT, rom_s3_new)
            s4.revert_item_row(w_idx, to_vanilla=True)
            s4.export_project(proj)
            s_van_new = ic.ItemConfigSession(ROOT)
            s_van_new.update_item_row(w_idx, {"威力": 5})
            man_van_new = s_van_new.export_project(proj)
            self.assertEqual(man_van_new["gamedata_patches"], ["Item.bin"])

            # Round-7 P2 #1: extract_mod_project old-format Item.msbt.zst edited and exported back cleanly
            src_msg_mod = t / "src_msg_mod"
            (src_msg_mod / "GameData").mkdir(parents=True)
            (src_msg_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", src_msg_mod / "GameData" / "Item.bin")
            mdoc = msbt.load_doc(str(CNZH / "Item.msbt.zst"))
            mdoc.set_text("MIID_IronSword", "提取测试铁剑{0}", encode_args=True)
            msbt.save_doc(mdoc, str(src_msg_mod / "Msg" / "CNzh" / "Item.msbt.zst"))

            ext_msg_proj = t / "ext_msg_proj"
            ext_msg_man = mp.extract_mod_project(ROOT, src_msg_mod, ext_msg_proj)
            self.assertEqual(ext_msg_man["msg_patches"], ["CNzh/Item.msbt.zst"])
            self.assertNotIn("item_editor_exports", ext_msg_man)

            s_ext_msg = ic.ItemConfigSession(ROOT, src_msg_mod)
            s_ext_msg.set_msg_text("MIID_IronSword", "重命名后铁剑{0}")
            ext_msg_man2 = s_ext_msg.export_project(ext_msg_proj)
            self.assertEqual(ext_msg_man2["msg_patches"], ["CNzh/Item.msbt.zst"])
            ext_msg_built = t / "ext_msg_built"
            mp.build_mod(ROOT, ext_msg_proj, ext_msg_built)
            rebuilt_msg_doc = msbt.load_doc(str(ext_msg_built / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(ic._decode_arg_text(rebuilt_msg_doc, "MIID_IronSword"), "重命名后铁剑{0}")

            # Round-7 P2 #2: Windows locking handles transient contention, timeout, and immediate EINVAL
            fake_calls: list[int] = []
            unlock_calls: list[int] = []

            class FakeMsvcrt(types.ModuleType):
                LK_LOCK = 1
                LK_UNLCK = 0

                def locking(self, fd, mode, nbytes):
                    if mode == self.LK_UNLCK:
                        unlock_calls.append(mode)
                        return
                    fake_calls.append(mode)
                    if mode_behavior["mode"] == "transient" and len(fake_calls) < 3:
                        raise OSError(errno.EDEADLK, "Resource deadlock avoided")
                    if mode_behavior["mode"] == "timeout":
                        raise OSError(errno.EACCES, "Permission denied")
                    if mode_behavior["mode"] == "einval":
                        raise OSError(errno.EINVAL, "Invalid argument")

            fake_msvcrt = FakeMsvcrt("msvcrt")
            mode_behavior = {"mode": "transient"}
            win_proj = t / "win_lock_proj"
            win_proj.mkdir()

            with mock.patch.dict(sys.modules, {"fcntl": None, "msvcrt": fake_msvcrt}), \
                 mock.patch.object(mp.sys, "platform", "win32"):
                # (a) Transient contention succeeds and unlocks once
                fake_calls.clear()
                unlock_calls.clear()
                with mp.project_export_lock(win_proj, timeout_sec=1.0):
                    pass
                self.assertEqual(len(fake_calls), 3)
                self.assertEqual(len(unlock_calls), 1)

                # (b) Persistent contention times out and does NOT unlock
                mode_behavior["mode"] = "timeout"
                fake_calls.clear()
                unlock_calls.clear()
                with self.assertRaises(TimeoutError):
                    with mp.project_export_lock(win_proj, timeout_sec=0.08):
                        pass
                self.assertGreaterEqual(len(fake_calls), 1)
                self.assertEqual(unlock_calls, [])

                # (c) Permanent EINVAL raises immediately without retrying or unlocking
                mode_behavior["mode"] = "einval"
                fake_calls.clear()
                unlock_calls.clear()
                with self.assertRaises(OSError) as ctx_einval:
                    with mp.project_export_lock(win_proj, timeout_sec=5.0):
                        pass
                self.assertEqual(ctx_einval.exception.errno, errno.EINVAL)
                self.assertEqual(len(fake_calls), 1)
                self.assertEqual(unlock_calls, [])

    def test_round8_p2_per_entry_args_snapshot_build_and_bounded_locks(self):
        import errno
        import shutil
        import subprocess
        import sys
        import threading
        import time
        import types
        from unittest import mock
        import item_config as ic

        if (
            not (GAMEDATA / "Item.bin").is_file()
            or not (GAMEDATA / "Skill.bin").is_file()
            or not (CNZH / "Item.msbt.zst").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-8 P2 #1: Per-entry arg_labels keeps literal {0} and real control tags intact,
            # while remaining compatible with legacy global encode_args=True
            src_mod = t / "mixed_args_mod"
            (src_mod / "GameData").mkdir(parents=True)
            (src_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", src_mod / "GameData" / "Item.bin")
            shutil.copy2(GAMEDATA / "Skill.bin", src_mod / "GameData" / "Skill.bin")

            mdoc = msbt.load_doc(str(CNZH / "Item.msbt.zst"))
            mdoc.set_text("MIID_IronSword", "旧铁剑{0}字样", encode_args=False)
            mdoc.set_text("MIID_H_IronSword", "说明数值{0}固定", encode_args=True)
            lit_orig_bytes = mdoc.txt_entries[mdoc.labels["MIID_IronSword"]]
            arg_orig_bytes = mdoc.txt_entries[mdoc.labels["MIID_H_IronSword"]]
            self.assertNotIn(b"\x0e\x01\x00", lit_orig_bytes)
            self.assertIn(b"\x0e\x01\x00\x00\x00\x00\x00", arg_orig_bytes)
            msbt.save_doc(mdoc, str(src_mod / "Msg" / "CNzh" / "Item.msbt.zst"))

            mixed_proj = t / "mixed_proj"
            s_mixed = ic.ItemConfigSession(ROOT, src_mod)
            man1 = s_mixed.export_project(mixed_proj)
            self.assertEqual(man1["msg_patches"], ["CNzh/Item.msbt.zst"])

            # Edit a 3rd entry on reopened session and write back to existing project
            s_reopen = ic.ItemConfigSession(ROOT, src_mod)
            s_reopen.set_msg_text("MIID_SteelSword", "第三条修改文本")
            s_reopen.export_project(mixed_proj)

            patch_obj = json.loads(
                (mixed_proj / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").read_text(encoding="utf-8")
            )
            self.assertEqual(patch_obj.get("arg_labels"), ["MIID_H_IronSword"])
            self.assertNotIn("MIID_IronSword", patch_obj.get("arg_labels", []))

            built_mixed = t / "built_mixed"
            mp.build_mod(ROOT, mixed_proj, built_mixed)
            rebuilt_doc = msbt.load_doc(str(built_mixed / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(rebuilt_doc.txt_entries[rebuilt_doc.labels["MIID_IronSword"]], lit_orig_bytes)
            self.assertEqual(rebuilt_doc.txt_entries[rebuilt_doc.labels["MIID_H_IronSword"]], arg_orig_bytes)
            self.assertEqual(ic._decode_arg_text(rebuilt_doc, "MIID_SteelSword"), "第三条修改文本")

            # Legacy global encode_args=True without arg_labels stays backwards compatible
            legacy_proj = t / "legacy_global_proj"
            (legacy_proj / "patches" / "msg" / "CNzh").mkdir(parents=True)
            (legacy_proj / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").write_text(
                json.dumps(
                    {
                        "encode_args": True,
                        "added": {},
                        "modified": {"MIID_H_IronSword": "旧全局{1}标签"},
                        "removed": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            built_legacy = t / "built_legacy"
            mp.build_mod(ROOT, legacy_proj, built_legacy)
            legacy_doc = msbt.load_doc(str(built_legacy / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertIn(b"\x0e\x01\x00\x01\x00\x00\x00", legacy_doc.txt_entries[legacy_doc.labels["MIID_H_IronSword"]])

            # Round-8 P2 #2: build_mod locks project and snapshots consistently against paused mid-commit export
            conc_proj = t / "conc_proj"
            s_conc = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(s_conc.items_table().rows) if r.key == "IID_木製の剣")
            sk_tbl = s_conc.skill_table()
            sk_key = next(r.key for r in sk_tbl.rows if r.key and not r.key.startswith("SID_>"))
            sk_idx = next(i for i, r in enumerate(sk_tbl.rows) if r.key == sk_key)

            s_conc.update_item_row(w_idx, {"威力": 7})
            s_conc.update_skill_row(sk_key, {"引数１": 1})
            s_conc.export_project(conc_proj)

            s_conc.update_item_row(w_idx, {"威力": 8})
            s_conc.update_skill_row(sk_key, {"引数１": 2})

            mid_pause_entered = threading.Event()
            resume_export = threading.Event()
            orig_os_replace = mp.os.replace

            def pausing_replace(src, dst):
                orig_os_replace(src, dst)
                if Path(dst).name == "Item.bin.patch.json":
                    mid_pause_entered.set()
                    resume_export.wait(timeout=5.0)

            build_done = threading.Event()
            build_errors: list[BaseException] = []
            conc_out = t / "conc_out"

            def run_build():
                try:
                    mp.build_mod(ROOT, conc_proj, conc_out)
                except BaseException as exc:
                    build_errors.append(exc)
                finally:
                    build_done.set()

            export_errors: list[BaseException] = []

            def run_export():
                try:
                    with mock.patch.object(mp.os, "replace", side_effect=pausing_replace):
                        s_conc.export_project(conc_proj)
                except BaseException as exc:
                    export_errors.append(exc)

            t_exp = threading.Thread(target=run_export)
            t_exp.start()
            self.assertTrue(mid_pause_entered.wait(timeout=5.0))

            t_bld = threading.Thread(target=run_build)
            t_bld.start()
            # Build MUST remain blocked until export releases the lock after replacing Skill.bin.patch.json
            self.assertFalse(build_done.wait(timeout=0.15))
            resume_export.set()
            t_exp.join(timeout=5.0)
            t_bld.join(timeout=5.0)

            self.assertEqual(export_errors, [])
            self.assertEqual(build_errors, [])
            built_item = gb.read_bin(conc_out / "GameData" / "Item.bin").table("アイテム").rows[w_idx].values["威力"]
            built_skill = gb.read_bin(conc_out / "GameData" / "Skill.bin").table("スキル").rows[sk_idx].values["引数１"]
            self.assertEqual((built_item, built_skill), (8, 2))

            # Round-8 P2 #3a: In-process thread RLock honors timeout_sec promptly (< full hold duration)
            thread_lock_proj = t / "thread_lock_proj"
            thread_lock_proj.mkdir()
            th_locked = threading.Event()
            th_release = threading.Event()

            def hold_thread_lock():
                with mp.project_export_lock(thread_lock_proj):
                    th_locked.set()
                    th_release.wait(timeout=5.0)

            th = threading.Thread(target=hold_thread_lock)
            th.start()
            self.assertTrue(th_locked.wait(timeout=2.0))
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError):
                with mp.project_export_lock(thread_lock_proj, timeout_sec=0.05):
                    pass
            elapsed_th = time.monotonic() - t0
            self.assertGreaterEqual(elapsed_th, 0.04)
            self.assertLess(elapsed_th, 0.22)
            time.sleep(0.05)
            th_release.set()
            th.join(timeout=5.0)
            with mp.project_export_lock(thread_lock_proj, timeout_sec=0.2):
                pass

            # Round-8 P2 #3c: Windows locking uses LK_NBLCK, bounds actual wait time, and does not unlock on timeout
            win_calls: list[int] = []
            win_unlocks: list[int] = []

            class FakeWinMsvcrt(types.ModuleType):
                LK_LOCK = 1
                LK_NBLCK = 2
                LK_UNLCK = 0

                def locking(self, fd, mode, nbytes):
                    if mode == self.LK_UNLCK:
                        win_unlocks.append(mode)
                        return
                    win_calls.append(mode)
                    raise OSError(errno.EACCES, "Permission denied")

            fake_win_msvcrt = FakeWinMsvcrt("msvcrt")
            win_proj2 = t / "win_lock_proj2"
            win_proj2.mkdir()
            with mock.patch.dict(sys.modules, {"fcntl": None, "msvcrt": fake_win_msvcrt}), \
                 mock.patch.object(mp.sys, "platform", "win32"):
                t2 = time.monotonic()
                with self.assertRaises(TimeoutError):
                    with mp.project_export_lock(win_proj2, timeout_sec=0.06):
                        pass
                elapsed_win = time.monotonic() - t2
            self.assertGreaterEqual(elapsed_win, 0.05)
            self.assertLess(elapsed_win, 0.25)
            self.assertGreaterEqual(len(win_calls), 2)
            self.assertTrue(all(m == fake_win_msvcrt.LK_NBLCK for m in win_calls))
            self.assertEqual(win_unlocks, [])

    def test_round9_p2_same_entry_mixed_args_and_extract_lock(self):
        import shutil
        import threading
        import time
        from unittest import mock
        import item_config as ic

        if (
            not (GAMEDATA / "Item.bin").is_file()
            or not (GAMEDATA / "Skill.bin").is_file()
            or not (CNZH / "Item.msbt.zst").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Round-9 P2 #1: Literal {0} and real {1} inside the SAME MSBT entry stay byte-identical
            src_mod = t / "same_entry_mixed_mod"
            (src_mod / "GameData").mkdir(parents=True)
            (src_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", src_mod / "GameData" / "Item.bin")
            shutil.copy2(GAMEDATA / "Skill.bin", src_mod / "GameData" / "Skill.bin")

            mdoc = msbt.load_doc(str(CNZH / "Item.msbt.zst"))
            mixed_lbl = "MIID_H_IronSword"
            mixed_segs = ["字面{0}与参数", 1, "末尾"]
            mdoc.set_segments(mixed_lbl, mixed_segs)
            orig_mixed_bytes = mdoc.txt_entries[mdoc.labels[mixed_lbl]]
            self.assertIn(b"{0}", orig_mixed_bytes)
            self.assertIn(b"\x0e\x01\x00\x01\x00\x00\x00", orig_mixed_bytes)
            msbt.save_doc(mdoc, str(src_mod / "Msg" / "CNzh" / "Item.msbt.zst"))

            mixed_proj = t / "same_entry_proj"
            s1 = ic.ItemConfigSession(ROOT, src_mod)
            s1.export_project(mixed_proj)

            s2 = ic.ItemConfigSession(ROOT, src_mod)
            s2.set_msg_text("MIID_SteelSword", "编辑第三条保留混合条目")
            s2.export_project(mixed_proj)

            built1 = t / "same_entry_built1"
            mp.build_mod(ROOT, mixed_proj, built1)
            doc1 = msbt.load_doc(str(built1 / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(doc1.txt_entries[doc1.labels[mixed_lbl]], orig_mixed_bytes)
            self.assertEqual(ic._decode_arg_text(doc1, "MIID_SteelSword"), "编辑第三条保留混合条目")

            # Reopen built1, edit another entry, write back to same project & rebuild -> still byte-identical
            s3 = ic.ItemConfigSession(ROOT, built1)
            s3.set_msg_text("MIID_SilverSword", "再次编辑另一条")
            s3.export_project(mixed_proj)
            built2 = t / "same_entry_built2"
            mp.build_mod(ROOT, mixed_proj, built2)
            doc2 = msbt.load_doc(str(built2 / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(doc2.txt_entries[doc2.labels[mixed_lbl]], orig_mixed_bytes)
            self.assertEqual(ic._decode_arg_text(doc2, "MIID_SilverSword"), "再次编辑另一条")

            # Round-9 P2 #2: extract_mod_project locks project, swaps atomically, and preserves root inode
            mod_old = t / "mod_old"
            mod_new = t / "mod_new"
            (mod_old / "GameData").mkdir(parents=True)
            (mod_new / "GameData").mkdir(parents=True)

            s_old = ic.ItemConfigSession(ROOT)
            w_idx = next(i for i, r in enumerate(s_old.items_table().rows) if r.key == "IID_木製の剣")
            sk_tbl = s_old.skill_table()
            sk_key = next(r.key for r in sk_tbl.rows if r.key and not r.key.startswith("SID_>"))
            sk_idx = next(i for i, r in enumerate(sk_tbl.rows) if r.key == sk_key)

            s_old.update_item_row(w_idx, {"威力": 7})
            s_old.update_skill_row(sk_key, {"引数１": 1})
            s_old.export_romfs(mod_old)

            s_new = ic.ItemConfigSession(ROOT)
            s_new.update_item_row(w_idx, {"威力": 8})
            s_new.update_skill_row(sk_key, {"引数１": 2})
            s_new.export_romfs(mod_new)

            ext_proj = t / "ext_conc_proj"
            mp.extract_mod_project(ROOT, mod_old, ext_proj)
            st_before = ext_proj.stat()
            orig_fs_id = (st_before.st_dev, st_before.st_ino)

            read_item_done = threading.Event()
            extract_done = threading.Event()
            build_errs: list[BaseException] = []
            extract_errs: list[BaseException] = []
            out_conc = t / "ext_conc_out"
            orig_json_loads = mp.json.loads

            def pausing_snapshot_loads(text, *args, **kwargs):
                res = orig_json_loads(text, *args, **kwargs)
                if isinstance(res, dict) and "tables" in res and "アイテム" in res.get("tables", {}):
                    read_item_done.set()
                    time.sleep(0.15)
                return res

            def run_build():
                try:
                    with mock.patch.object(mp.json, "loads", side_effect=pausing_snapshot_loads):
                        mp.build_mod(ROOT, ext_proj, out_conc)
                except BaseException as exc:
                    build_errs.append(exc)

            def run_extract():
                try:
                    mp.extract_mod_project(ROOT, mod_new, ext_proj)
                except BaseException as exc:
                    extract_errs.append(exc)
                finally:
                    extract_done.set()

            tb = threading.Thread(target=run_build)
            tb.start()
            self.assertTrue(read_item_done.wait(timeout=5.0))
            te = threading.Thread(target=run_extract)
            te.start()
            # extract MUST block behind build_mod's project_export_lock while build_mod pauses mid-snapshot
            self.assertFalse(extract_done.wait(timeout=0.08))
            tb.join(timeout=5.0)
            te.join(timeout=5.0)

            self.assertEqual(build_errs, [])
            self.assertEqual(extract_errs, [])
            st_after = ext_proj.stat()
            self.assertEqual((st_after.st_dev, st_after.st_ino), orig_fs_id)

            built_w = gb.read_bin(out_conc / "GameData" / "Item.bin").table("アイテム").rows[w_idx].values["威力"]
            built_sk = gb.read_bin(out_conc / "GameData" / "Skill.bin").table("スキル").rows[sk_idx].values["引数１"]
            self.assertEqual((built_w, built_sk), (7, 1))

            out_after_ext = t / "ext_conc_out_after"
            mp.build_mod(ROOT, ext_proj, out_after_ext)
            post_w = gb.read_bin(out_after_ext / "GameData" / "Item.bin").table("アイテム").rows[w_idx].values["威力"]
            post_sk = gb.read_bin(out_after_ext / "GameData" / "Skill.bin").table("スキル").rows[sk_idx].values["引数１"]
            self.assertEqual((post_w, post_sk), (8, 2))

    @unittest.skipIf(sys.platform == "win32", "POSIX flock tests require POSIX platform")
    def test_posix_project_export_lock_timeouts_and_deadline_recheck(self):
        import errno
        import fcntl
        import hashlib
        import subprocess
        import time
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # POSIX cross-process flock honors timeout_sec with LOCK_NB
            posix_proj = t / "posix_lock_proj"
            posix_proj.mkdir()
            lock_key = mp._canonical_project_lock_key(posix_proj)
            lock_name = f"fefw-proj-{hashlib.sha256(lock_key.encode('utf-8')).hexdigest()[:24]}.lock"
            lock_path = Path(tempfile.gettempdir()) / lock_name
            holder_code = (
                "import fcntl, sys\n"
                "p = sys.argv[1]\n"
                "with open(p, 'a+b') as fh:\n"
                "    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)\n"
                "    sys.stdout.write('LOCKED\\n')\n"
                "    sys.stdout.flush()\n"
                "    sys.stdin.read()\n"
            )
            with subprocess.Popen(
                [sys.executable, "-c", holder_code, str(lock_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                try:
                    assert proc.stdout is not None and proc.stdin is not None
                    line = proc.stdout.readline().strip()
                    self.assertEqual(line, "LOCKED")
                    t1 = time.monotonic()
                    with self.assertRaises(TimeoutError):
                        with mp.project_export_lock(posix_proj, timeout_sec=0.05):
                            pass
                    elapsed_posix = time.monotonic() - t1
                    self.assertGreaterEqual(elapsed_posix, 0.04)
                    self.assertLess(elapsed_posix, 0.25)
                    proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=5.0), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5.0)
            with mp.project_export_lock(posix_proj, timeout_sec=0.2):
                pass

            # Round-9 P3: File lock retry rechecks deadline BEFORE retrying and supports timeout_sec=0
            clk = {"now": 100.0, "free": False}
            flock_modes: list[int] = []
            sleeps: list[float] = []

            def fake_monotonic():
                return clk["now"]

            def fake_sleep(dt):
                sleeps.append(dt)
                clk["now"] = 100.09
                clk["free"] = True

            def fake_flock(fd, op):
                flock_modes.append(op)
                if op & fcntl.LOCK_UN:
                    return
                if not clk["free"]:
                    raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

            p3_proj = t / "p3_deadline_proj"
            p3_proj.mkdir()
            with mock.patch.object(mp.time, "monotonic", side_effect=fake_monotonic), \
                 mock.patch.object(mp.time, "sleep", side_effect=fake_sleep), \
                 mock.patch.object(fcntl, "flock", side_effect=fake_flock):
                with self.assertRaises(TimeoutError):
                    with mp.project_export_lock(p3_proj, timeout_sec=0.05):
                        pass
            self.assertEqual(flock_modes, [fcntl.LOCK_EX | fcntl.LOCK_NB])
            self.assertEqual(len(sleeps), 1)

            flock_modes.clear()
            sleeps.clear()
            clk["now"] = 200.0
            clk["free"] = False
            with mock.patch.object(mp.time, "monotonic", side_effect=fake_monotonic), \
                 mock.patch.object(mp.time, "sleep", side_effect=fake_sleep), \
                 mock.patch.object(fcntl, "flock", side_effect=fake_flock):
                with self.assertRaises(TimeoutError):
                    with mp.project_export_lock(p3_proj, timeout_sec=0):
                        pass
                self.assertEqual(flock_modes, [fcntl.LOCK_EX | fcntl.LOCK_NB])
                self.assertEqual(sleeps, [])

                flock_modes.clear()
                clk["free"] = True
                with mp.project_export_lock(p3_proj, timeout_sec=0):
                    pass
                self.assertEqual(flock_modes, [fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN])

    def test_round10_p1_p2_extract_rollback_direct_mixed_edit_and_extract_msbt_roundtrip(self):
        import re
        import shutil
        from unittest import mock
        import item_config as ic

        if (
            not (GAMEDATA / "Item.bin").is_file()
            or not (CNZH / "Item.msbt.zst").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # Prepare source mod with mixed entry (literal {0} + real arg {1} + suffix)
            src_mod = t / "r10_src_mod"
            (src_mod / "GameData").mkdir(parents=True)
            (src_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Item.bin", src_mod / "GameData" / "Item.bin")

            mdoc = msbt.load_doc(str(CNZH / "Item.msbt.zst"))
            mixed_lbl = "MIID_H_IronSword"
            mixed_segs = ["字面{0}与参数", 1, "保留后缀"]
            mdoc.set_segments(mixed_lbl, mixed_segs)
            orig_mixed_bytes = mdoc.txt_entries[mdoc.labels[mixed_lbl]]
            self.assertIn(b"{0}", orig_mixed_bytes)
            self.assertIn(b"\x0e\x01\x00\x01\x00\x00\x00", orig_mixed_bytes)
            self.assertIn("保留后缀".encode("utf-8"), orig_mixed_bytes)
            msbt.save_doc(mdoc, str(src_mod / "Msg" / "CNzh" / "Item.msbt.zst"))

            # Round-10 P2 #2: extract_mod_project -> build_mod preserves literal {0}, arg ID, and suffix
            direct_proj = t / "r10_direct_proj"
            mp.extract_mod_project(ROOT, src_mod, direct_proj)
            direct_built = t / "r10_direct_built"
            mp.build_mod(ROOT, direct_proj, direct_built)
            direct_doc = msbt.load_doc(str(direct_built / "Msg" / "CNzh" / "Item.msbt.zst"))
            self.assertEqual(direct_doc.txt_entries[direct_doc.labels[mixed_lbl]], orig_mixed_bytes)

            # Round-10 P2 #1a: Direct edit of mixed entry preserves literal {0} vs real {1}
            s_edit = ic.ItemConfigSession(ROOT, src_mod)
            s_edit.set_msg_text(mixed_lbl, "新增前缀字面{0}与参数{1}保留后缀")
            s_edit.export_project(direct_proj)
            edited_built = t / "r10_edited_built"
            mp.build_mod(ROOT, direct_proj, edited_built)
            edited_doc = msbt.load_doc(str(edited_built / "Msg" / "CNzh" / "Item.msbt.zst"))
            edited_bytes = edited_doc.txt_entries[edited_doc.labels[mixed_lbl]]
            expected_edited = msbt.encode_utf8_arg_segments(["新增前缀字面{0}与参数", 1, "保留后缀"])
            self.assertEqual(edited_bytes, expected_edited)

            # Round-10 P2 #1b: Manual JSON edit out-of-sync with arg_segments raises explicit error
            msg_json_path = direct_proj / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json"
            conflict_obj = json.loads(msg_json_path.read_text(encoding="utf-8"))
            conflict_obj["modified"][mixed_lbl] = "手改文字但未改分段{0}与参数{1}保留后缀"
            msg_json_path.write_text(json.dumps(conflict_obj, ensure_ascii=False, indent=2), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_conflict:
                mp.build_mod(ROOT, direct_proj, t / "r10_conflict_built")
            self.assertIn(mixed_lbl, str(ctx_conflict.exception))
            self.assertIn("arg_segments", str(ctx_conflict.exception))

            # Round-10 P1a: KeyboardInterrupt mid-extract commit restores original project & cleans backup
            proj_kb = t / "r10_proj_kb"
            mp.extract_mod_project(ROOT, src_mod, proj_kb, name="orig-proj")
            orig_manifest_bytes = (proj_kb / "mod.json").read_bytes()
            orig_msg_patch_bytes = (proj_kb / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").read_bytes()
            kb_inode = proj_kb.stat().st_ino

            orig_replace = mp.os.replace

            def kb_interrupt_replace(src, dst):
                src_p = Path(src)
                dst_p = Path(dst)
                # Interrupt while installing staged item back into proj_kb (after old entries moved to backup)
                if dst_p.parent == proj_kb and ".stg-" in str(src_p.parent):
                    raise KeyboardInterrupt("simulated Ctrl+C")
                return orig_replace(src, dst)

            with mock.patch.object(mp.os, "replace", side_effect=kb_interrupt_replace):
                with self.assertRaises(KeyboardInterrupt):
                    mp.extract_mod_project(ROOT, src_mod, proj_kb, name="new-proj")

            self.assertEqual(proj_kb.stat().st_ino, kb_inode)
            self.assertEqual((proj_kb / "mod.json").read_bytes(), orig_manifest_bytes)
            self.assertEqual(
                (proj_kb / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").read_bytes(),
                orig_msg_patch_bytes,
            )
            self.assertEqual([p for p in t.iterdir() if p.name.startswith(f".{proj_kb.name}.bak-")], [])

            # Round-10 P1b: When rollback itself fails, backup directory is preserved & surfaced in error
            def fail_commit_and_rollback(src, dst):
                src_p = Path(src)
                dst_p = Path(dst)
                if dst_p.parent == proj_kb and ".stg-" in str(src_p.parent):
                    raise OSError("disk commit failure")
                if dst_p.parent == proj_kb and ".bak-" in str(src_p.parent):
                    raise OSError("rollback restore failure")
                return orig_replace(src, dst)

            with mock.patch.object(mp.os, "replace", side_effect=fail_commit_and_rollback):
                with self.assertRaises(RuntimeError) as ctx_rb:
                    mp.extract_mod_project(ROOT, src_mod, proj_kb, name="new-proj-2")

            m_bak = re.search(r"([^\s；;]+\.bak-[^\s；;]+)", str(ctx_rb.exception))
            self.assertIsNotNone(m_bak)
            preserved_bak = Path(m_bak.group(1))
            self.assertTrue(preserved_bak.is_dir())
            self.assertEqual((preserved_bak / "mod.json").read_bytes(), orig_manifest_bytes)
            self.assertEqual(
                (preserved_bak / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").read_bytes(),
                orig_msg_patch_bytes,
            )


    def test_skill_config_parse_edit_clone_export_and_g0_sync(self):
        import shutil
        import zstandard
        import g0_plan
        import item_config as ic
        import skill_config as skc

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Skill.bin").is_file():
            self.skipTest("myMod Skill.bin not present")
        if not (GAMEDATA / "Skill.bin").is_file() or not (CNZH / "Skill.msbt.zst").is_file():
            self.skipTest("Vanilla Skill.bin / Skill.msbt.zst not present")

        # 1. Helper round-trips: 2D skill list & range grid
        parsed_2d = skc.parse_2d_skill_list("SID_弓 & SID_戦技[攻], SID_特効")
        self.assertEqual(parsed_2d, [["SID_弓", "SID_戦技[攻]"], ["SID_特効"]])
        self.assertEqual(skc.format_2d_skill_list(parsed_2d), "SID_弓 & SID_戦技[攻], SID_特効")
        self.assertEqual(skc.parse_2d_skill_list('[{"x": 1}]') if False else skc.parse_2d_skill_list('[["A","B"],["C"]]'), [["A", "B"], ["C"]])

        sess = ic.ItemConfigSession(ROOT, mymod_dir)
        tbl = sess.skill_table()
        self.assertIsNotNone(tbl)
        self.assertEqual(len(tbl.rows), 3715)
        self.assertGreater(len(sess.skill_dlc_rows()), 0)

        # Cross-references check
        refs = sess.find_skill_references("SID_G0_TH_Art_Ruptured_Heaven")
        self.assertTrue(any("IID_G0_TH_Weapon_Sword_of_the_Creator" in s for s in refs["items"]))

        # Status check on vanilla vs mod-added skill
        hard_idx = next(i for i, r in enumerate(tbl.rows) if r.key == "SID_剛撃")
        self.assertEqual(sess.skill_row_status(hard_idx).origin_status, "vanilla")
        royal_idx = next(i for i, r in enumerate(tbl.rows) if r.key == "SID_G0_Royal")
        self.assertEqual(sess.skill_row_status(royal_idx).origin_status, "mod_added")

        # Range & blessing parsing
        rt = sess.skill_range_table()
        self.assertIsNotNone(rt)
        cross_grp = next(g for g in rt.groups if g.name == "RID_クロス1")
        grid_info = skc.parse_range_grid(cross_grp)
        self.assertEqual(grid_info["height"], 3)
        self.assertGreater(grid_info["active_count"], 0)

        # Edit scalar, float multiplier, s16[] value, 2D skill array, bitmask, and MSBT text with {0} arg tag
        abs_idx = next(i for i, r in enumerate(tbl.rows) if r.key == "SID_絶対防御" or r.values.get("名前") == "MSID_AbsoluteDefense")
        abs_row = tbl.rows[abs_idx]
        self.assertEqual(sess.skill_msg_text("MSID_AbsoluteDefense"), "绝对防御{0}")
        sess.update_skill_row(
            abs_row.key,
            {
                "物攻": 11,
                "物攻#2": 1.25,
                "値": "5, 10",
                "必要スキル": "SID_剣 & SID_戦技[攻], SID_槍",
                "表示": "0x000f",
            },
            name_zh="绝对防御改{0}",
            help_zh="自定义说明文本",
        )
        self.assertTrue(sess._skill_dirty)
        self.assertTrue(sess._skill_msg_dirty)
        self.assertEqual(abs_row.values["物攻"], 11)
        self.assertAlmostEqual(abs_row.values["物攻#2"], 1.25, places=5)
        self.assertEqual(abs_row.values["値"], [5, 10])
        self.assertEqual(abs_row.values["必要スキル"], [["SID_剣", "SID_戦技[攻]"], ["SID_槍"]])
        self.assertEqual(abs_row.values["表示"], 0x000F)
        self.assertEqual(sess.skill_msg_text("MSID_AbsoluteDefense"), "绝对防御改{0}")
        self.assertTrue(sess.skill_msg_doc.label_has_arg_tag("MSID_AbsoluteDefense"))

        # Clone, revert, reference-guarded delete, and clean delete
        cloned_idx = sess.clone_skill_row(
            hard_idx,
            "SID_TEST_CUSTOM_ART",
            new_name_label="MSID_TEST_CUSTOM_ART",
            new_name_zh="测试自定义战技",
            new_help_label="MSID_H_TEST_CUSTOM_ART",
            new_help_zh="测试战技说明",
        )
        self.assertEqual(tbl.rows[cloned_idx].key, "SID_TEST_CUSTOM_ART")
        self.assertEqual(sess.skill_name("SID_TEST_CUSTOM_ART"), "测试自定义战技")
        with self.assertRaises(ValueError):
            sess.delete_added_skill_row(hard_idx)
        # Assign cloned skill to IID_木製の剣 -> deleting must fail and cite IID_木製の剣
        sword_idx = next(i for i, r in enumerate(sess.items_table().rows) if r.key == "IID_木製の剣")
        orig_sword_eq = list(sess.items_table().rows[sword_idx].values.get("装備スキル", []) or [])
        sess.update_item_row(sword_idx, {"装備スキル": orig_sword_eq + ["SID_TEST_CUSTOM_ART"]})
        with self.assertRaises(ValueError) as ref_ctx:
            sess.delete_added_skill_row(cloned_idx)
        self.assertIn("IID_木製の剣", str(ref_ctx.exception))
        sess.update_item_row(sword_idx, {"装備スキル": orig_sword_eq})
        self.assertTrue(sess.delete_added_skill_row(cloned_idx))
        self.assertIsNone(sess.find_editable_skill_row("SID_TEST_CUSTOM_ART"))

        # Edit range grid & blessing
        new_grid = [list(r.values["範囲"]) for r in cross_grp.rows]
        new_grid[1][6] = 2
        sess.update_range_group("RID_クロス1", new_grid)
        sess.update_blessing_row("MIR_マーズ", {"経験１": 30})

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Export RomFS + Project & rebuild
            out_romfs = t / "romfs"
            cnt = sess.export_romfs(out_romfs)
            self.assertGreaterEqual(cnt["gamedata"], 2)
            self.assertGreaterEqual(cnt["msg"], 1)
            re_skill = gb.read_bin(out_romfs / "GameData" / "Skill.bin")
            re_abs = next(r for r in re_skill.table("スキル").rows if r.key == abs_row.key)
            self.assertEqual(re_abs.values["物攻"], 11)
            self.assertEqual(re_abs.values["値"], [5, 10])
            self.assertEqual(re_abs.values["必要スキル"], [["SID_剣", "SID_戦技[攻]"], ["SID_槍"]])
            re_mir = next(r for r in re_skill.table("加護").rows if r.key == "MIR_マーズ")
            self.assertEqual(re_mir.values["経験１"], 30)
            re_sdoc = msbt.load_doc(str(out_romfs / "Msg" / "CNzh" / "Skill.msbt.zst"))
            self.assertTrue(re_sdoc.label_has_arg_tag("MSID_AbsoluteDefense"))
            self.assertEqual(ic._decode_arg_text(re_sdoc, "MSID_AbsoluteDefense"), "绝对防御改{0}")

            proj = t / "proj"
            man = sess.export_project(proj)
            self.assertIn("Skill.bin", man["gamedata_patches"])
            self.assertIn("CNzh/Skill.msbt.zst", man["msg_patches"])
            built = t / "built_romfs"
            mp.build_mod(ROOT, proj, built)
            built_sdoc = msbt.load_doc(str(built / "Msg" / "CNzh" / "Skill.msbt.zst"))
            self.assertTrue(built_sdoc.label_has_arg_tag("MSID_AbsoluteDefense"))
            self.assertEqual(ic._decode_arg_text(built_sdoc, "MSID_AbsoluteDefense"), "绝对防御改{0}")

            # Save back to a G0 mod copy & verify Skill.bin.plan + Skill.msbt.zst.plan + resources.bin
            copy_mod = t / "g0_copy"
            for sub in (
                "g0-data/GameData/Item.bin",
                "g0-data/GameData/Item.bin.plan",
                "g0-data/GameData/Skill.bin",
                "g0-data/GameData/Skill.bin.plan",
                "g0-data/Msg/CNzh/Skill.msbt.zst",
                "g0-data/Msg/CNzh/Skill.msbt.zst.plan",
                "g0-data/resources.bin",
                "resource-manifest.json",
            ):
                dst = copy_mod / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mymod_dir / sub, dst)

            g0_sess = ic.ItemConfigSession(ROOT, copy_mod)
            g0_sess.update_skill_row("SID_剛撃", {"物攻": 9}, name_zh="刚击测试")
            res = g0_sess.save_to_mod_dir()
            self.assertTrue(res["g0_synced"])
            self.assertFalse(g0_sess.has_unsaved_changes())

            # Verify G0 plans match & apply cleanly against vanilla
            dctx = zstandard.ZstdDecompressor()
            van_skill_bytes = (GAMEDATA / "Skill.bin").read_bytes()
            saved_skill_bytes = (copy_mod / "g0-data" / "GameData" / "Skill.bin").read_bytes()
            skill_plan = g0_plan.plan_table(van_skill_bytes, saved_skill_bytes)
            self.assertEqual(
                (copy_mod / "g0-data" / "GameData" / "Skill.bin.plan").read_bytes(),
                g0_plan.encode_table_plan(skill_plan),
            )
            merged_skill, skill_merge_info = g0_plan.merge_table(van_skill_bytes, saved_skill_bytes, skill_plan)
            self.assertEqual(skill_merge_info["conflicts"], [])
            self.assertEqual(
                gb.diff_bins(gb.read_bin(merged_skill), gb.read_bin(saved_skill_bytes)),
                {"tables": {}},
            )

            van_smsg_raw = dctx.decompress((CNZH / "Skill.msbt.zst").read_bytes())
            saved_smsg_raw = dctx.decompress((copy_mod / "g0-data" / "Msg" / "CNzh" / "Skill.msbt.zst").read_bytes())
            smsg_plan = g0_plan.plan_message(van_smsg_raw, saved_smsg_raw)
            self.assertEqual(
                (copy_mod / "g0-data" / "Msg" / "CNzh" / "Skill.msbt.zst.plan").read_bytes(),
                g0_plan.encode_message_plan(smsg_plan),
            )
            merged_smsg, smsg_merge_info = g0_plan.merge_message(van_smsg_raw, saved_smsg_raw, smsg_plan)
            self.assertEqual(smsg_merge_info["conflicts"], [])
            self.assertEqual(
                msbt.load_doc_bytes(merged_smsg).get_texts(),
                msbt.load_doc_bytes(saved_smsg_raw).get_texts(),
            )

    def test_skill_config_gui_smoke_and_shared_session(self):
        import tkinter as tk
        from mod_viewer import ModViewerApp

        mymod_dir = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"
        if not (mymod_dir / "g0-data" / "GameData" / "Skill.bin").is_file():
            self.skipTest("myMod Skill.bin not present")
        if not (GAMEDATA / "Skill.bin").is_file():
            self.skipTest("Vanilla Skill.bin not present")

        try:
            app = ModViewerApp(vanilla_dir=ROOT, mod_dir=mymod_dir, initial_mode="item_edit")
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        from test_mod_ref_guard import expect_edit_previews
        expect_edit_previews(self, 'SID_G0_TH_Art_Ruptured_Heaven')
        app.withdraw()
        try:
            app.update_idletasks()
            self.assertIsNotNone(app._item_editor)
            shared_sess = app._item_editor.session
            self.assertIsNotNone(shared_sess)

            # Jump from Item editor to Skill editor via shared callback
            app._open_skill_in_editor("SID_G0_TH_Art_Ruptured_Heaven")
            app.update_idletasks()
            self.assertIsNotNone(app._skill_editor)
            self.assertIs(app._skill_editor.session, shared_sess)
            self.assertIsNotNone(app._skill_editor._cur_skill_idx)
            self.assertIn("SID_G0_TH_Art_Ruptured_Heaven", app._skill_editor.s_title.cget("text"))

            # Edit skill in UI and verify shared session updates
            app._skill_editor._svar("物攻").set("18")
            app._skill_editor._s_name_zh_var.set("霸天改")
            app._skill_editor._apply_skill_edit()
            row = shared_sess.find_editable_skill_row("SID_G0_TH_Art_Ruptured_Heaven")
            self.assertEqual(row.values["物攻"], 18)
            self.assertEqual(shared_sess.skill_name("SID_G0_TH_Art_Ruptured_Heaven"), "霸天改")
            self.assertTrue(app._item_editor.has_unsaved_changes())

            # Exercise Ranges, Blessings, and DLC subviews
            app._skill_editor._subview.set("ranges")
            app._skill_editor._on_subview_change()
            self.assertGreater(len(app._skill_editor.range_tree.get_children()), 0)
            app._skill_editor.range_tree.selection_set("RID_クロス1")
            app._skill_editor._on_range_select()
            self.assertEqual(app._skill_editor._cur_range_name, "RID_クロス1")

            app._skill_editor._subview.set("blessings")
            app._skill_editor._on_subview_change()
            self.assertEqual(len(app._skill_editor.blessing_tree.get_children()), 8)
            app._skill_editor.blessing_tree.selection_set("MIR_マーズ")
            app._skill_editor._on_blessing_select()
            app._skill_editor.b_vars["経験１"].set("28")
            app._skill_editor._apply_blessing_edit()
            mir = next(r for r in shared_sess.skill_blessing_table().rows if r.key == "MIR_マーズ")
            self.assertEqual(mir.values["経験１"], 28)

            app._skill_editor._subview.set("dlc")
            app._skill_editor._on_subview_change()
            self.assertGreater(len(app._skill_editor.dlc_tree.get_children()), 0)
        finally:
            app.destroy()

    def test_build_mod_atomic_staging_readback_and_rollback(self) -> None:
        """build_mod stages in sibling temp dir, readback-verifies, swaps atomically, and rolls back on failure."""
        import os
        import shutil
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            proj = t / "proj"
            (proj / "assets" / "romfs" / "Custom").mkdir(parents=True)
            (proj / "assets" / "romfs" / "Custom" / "hello.bin").write_bytes(b"NEW_ASSET_V2")

            # Seed a real minimal GameData patch + Terrain patch
            item_p = GAMEDATA / "Item.bin"
            if item_p.is_file():
                van_bf = gb.read_bin(item_p)
                mod_bf = copy.deepcopy(van_bf)
                mod_bf.table("アイテム").rows[0].values["値段"] = 777
                (proj / "patches" / "gamedata").mkdir(parents=True)
                (proj / "patches" / "gamedata" / "Item.bin.patch.json").write_text(
                    json.dumps(mp.build_bin_patch(van_bf, mod_bf), ensure_ascii=False),
                    encoding="utf-8",
                )
            (proj / "patches" / "terrains").mkdir(parents=True)
            (proj / "patches" / "terrains" / "t1.txt.patch.json").write_text(
                json.dumps({"grid": [[1, 2]]}, ensure_ascii=False),
                encoding="utf-8",
            )

            out = t / "out_romfs"
            sentinel = out / "old_keep.txt"
            out.mkdir()
            sentinel.write_bytes(b"OLD_GOOD_DATA")

            # 1. Dangerous overlap & symlink target rejection
            with self.assertRaises(ValueError):
                mp.build_mod(ROOT, proj, proj)
            with self.assertRaises(ValueError):
                mp.build_mod(ROOT, proj, t)  # ancestor of project_dir
            with self.assertRaises(ValueError):
                mp.build_mod(ROOT, proj, ROOT)  # vanilla root
            link_out = t / "link_out"
            link_out.symlink_to(out)
            with self.assertRaises(ValueError):
                mp.build_mod(ROOT, proj, link_out)
            self.assertEqual(sentinel.read_bytes(), b"OLD_GOOD_DATA")

            # 2. Mid-build failure (missing vanilla bin) leaves old out_romfs untouched & cleans temp dir
            bad_proj = t / "bad_proj"
            shutil.copytree(proj, bad_proj)
            (bad_proj / "patches" / "gamedata" / "DoesNotExist.bin.patch.json").write_text(
                json.dumps({"tables": {}}), encoding="utf-8"
            )
            with self.assertRaises(FileNotFoundError):
                mp.build_mod(ROOT, bad_proj, out)
            self.assertEqual(sentinel.read_bytes(), b"OLD_GOOD_DATA")
            leftovers = [p.name for p in t.iterdir() if ".build-" in p.name or ".bak-" in p.name]
            self.assertEqual(leftovers, [])

            # 3. Readback failure aborts BEFORE touching old out_romfs
            orig_write_bin = gb.write_bin
            with mock.patch("gamedata_bin.write_bin", side_effect=lambda bf: b"CORRUPT_BYTES"):
                with self.assertRaises(Exception):
                    mp.build_mod(ROOT, proj, out)
            self.assertEqual(sentinel.read_bytes(), b"OLD_GOOD_DATA")
            leftovers = [p.name for p in t.iterdir() if ".build-" in p.name or ".bak-" in p.name]
            self.assertEqual(leftovers, [])

            # 4. Atomic swap failure (2nd os.rename fails) rolls back backup -> out_romfs
            real_rename = os.rename
            call_count = [0]

            def _fail_second_rename(src, dst):
                call_count[0] += 1
                if call_count[0] == 2:
                    raise OSError("simulated swap failure")
                return real_rename(src, dst)

            with mock.patch("mod_project.os.rename", side_effect=_fail_second_rename):
                with self.assertRaises(OSError):
                    mp.build_mod(ROOT, proj, out)
            self.assertTrue(out.is_dir())
            self.assertEqual(sentinel.read_bytes(), b"OLD_GOOD_DATA")
            leftovers = [p.name for p in t.iterdir() if ".build-" in p.name or ".bak-" in p.name]
            self.assertEqual(leftovers, [])

            # 5. clean=False preserves unrelated files while writing new ones
            counts_nc = mp.build_mod(ROOT, proj, out, clean=False)
            self.assertEqual(counts_nc["assets"], 1)
            self.assertEqual(sentinel.read_bytes(), b"OLD_GOOD_DATA")
            self.assertEqual((out / "Custom" / "hello.bin").read_bytes(), b"NEW_ASSET_V2")

            # 6. clean=True replaces cleanly, removes old sentinel & leaves no temp/bak dirs
            counts_c = mp.build_mod(ROOT, proj, out, clean=True)
            self.assertEqual(counts_c["assets"], 1)
            self.assertEqual(counts_c["terrains"], 1)
            self.assertFalse(sentinel.exists())
            self.assertEqual((out / "Custom" / "hello.bin").read_bytes(), b"NEW_ASSET_V2")
            leftovers = [p.name for p in t.iterdir() if ".build-" in p.name or ".bak-" in p.name]
            self.assertEqual(leftovers, [])

    def test_r1_build_mod_overlap_symlink_and_msbt_readback(self) -> None:
        """Round 1 P1-01, P1-02, P2-02: bidirectional overlap, clean=False symlink guard, and full MSBT byte readback."""
        import shutil
        import zstandard
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = t / "van"
            (van / "GameData").mkdir(parents=True)
            (van / "Msg" / "CNzh").mkdir(parents=True)
            (van / "Layout" / "Textures").mkdir(parents=True)
            van_item = GAMEDATA / "Item.bin"
            if van_item.is_file():
                shutil.copy2(van_item, van / "GameData" / "Item.bin")
            van_msg_src = CNZH / "Item.msbt.zst"
            if van_msg_src.is_file():
                shutil.copy2(van_msg_src, van / "Msg" / "CNzh" / "Item.msbt.zst")
            van_msg_sentinel = van / "Msg" / "keep.txt"
            van_msg_sentinel.write_bytes(b"VAN_MSG_KEEP")
            van_layout_sentinel = van / "Layout" / "keep.txt"
            van_layout_sentinel.write_bytes(b"VAN_LAYOUT_KEEP")
            van_gd_sentinel = van / "GameData" / "keep.bin"
            van_gd_sentinel.write_bytes(b"VAN_GD_KEEP")

            proj = t / "proj"
            (proj / "patches" / "gamedata").mkdir(parents=True)
            (proj / "assets" / "romfs" / "Custom").mkdir(parents=True)
            (proj / "assets" / "romfs" / "Custom" / "x.bin").write_bytes(b"NEW_X_CONTENT")
            patch_sentinel = proj / "patches" / "keep.json"
            patch_sentinel.write_text("{}", encoding="utf-8")

            # P1-01: bidirectional overlap with project subdirs and vanilla resource dirs MUST be rejected
            alias_to_msg = t / "alias_to_msg"
            alias_to_msg.symlink_to(van / "Msg")
            for bad_out in (
                proj / "patches",
                proj / "assets",
                van / "Msg",
                van / "Msg" / "sub",
                van / "Layout",
                van / "GameData",
                van / "GameData" / ".." / "Msg",
                alias_to_msg,
            ):
                with self.assertRaises(ValueError, msg=f"Should reject {bad_out}"):
                    mp.build_mod(van, proj, bad_out)
            self.assertEqual(patch_sentinel.read_text(encoding="utf-8"), "{}")
            self.assertEqual(van_msg_sentinel.read_bytes(), b"VAN_MSG_KEEP")
            self.assertEqual(van_layout_sentinel.read_bytes(), b"VAN_LAYOUT_KEEP")
            self.assertEqual(van_gd_sentinel.read_bytes(), b"VAN_GD_KEEP")

            # Normal sibling subdir inside vanilla root (repo-layout compatibility) still succeeds
            repo_out = van / "out_mod_ok"
            counts_ok = mp.build_mod(van, proj, repo_out)
            self.assertEqual(counts_ok["assets"], 1)
            self.assertEqual((repo_out / "Custom" / "x.bin").read_bytes(), b"NEW_X_CONTENT")

            # P1-02: clean=False MUST reject symlinked ancestor pointing to vanilla GameData or external dir
            ext_dir = t / "ext_target"
            ext_dir.mkdir()
            (ext_dir / "x.bin").write_bytes(b"EXT_ORIG")
            for link_target, target_file, expected_bytes in (
                (van / "GameData", van / "GameData" / "x.bin", None),
                (ext_dir, ext_dir / "x.bin", b"EXT_ORIG"),
            ):
                out_nc = t / f"out_nc_{link_target.name}"
                out_nc.mkdir()
                (out_nc / "Custom").symlink_to(link_target)
                with self.assertRaises(ValueError):
                    mp.build_mod(van, proj, out_nc, clean=False)
                if expected_bytes is None:
                    self.assertFalse(target_file.exists())
                else:
                    self.assertEqual(target_file.read_bytes(), expected_bytes)

            # P2-02: MSBT readback MUST reject trailing garbage, truncated Zstd, and aux-section mutation
            if van_msg_src.is_file():
                msg_proj = t / "msg_proj"
                (msg_proj / "patches" / "msg" / "CNzh").mkdir(parents=True)
                van_doc = msbt.load_doc(str(van_msg_src))
                first_lbl = next(iter(van_doc.labels))
                (msg_proj / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json").write_text(
                    json.dumps({"modified": {first_lbl: "测试文本改"}}, ensure_ascii=False),
                    encoding="utf-8",
                )
                out_msbt = t / "out_msbt"
                out_msbt.mkdir()
                msbt_sentinel = out_msbt / "old_sentinel.txt"
                msbt_sentinel.write_bytes(b"KEEP_ME")

                orig_write_bytes = Path.write_bytes

                def _make_corrupt_writer(mode: str):
                    def _wrapped(self_p: Path, data: bytes) -> int:
                        if self_p.name == "Item.msbt.zst" and ".build-" in str(self_p):
                            if mode == "tail":
                                return orig_write_bytes(self_p, data + b"bad")
                            if mode == "trunc":
                                return orig_write_bytes(self_p, data[:-4])
                            if mode == "aux":
                                raw = zstandard.ZstdDecompressor().decompress(data)
                                mut = bytearray(raw)
                                # Flip a version/reserved header byte without altering labels or txt_entries
                                mut[0x0D] ^= 0x01
                                re_z = zstandard.ZstdCompressor(level=19).compress(bytes(mut))
                                return orig_write_bytes(self_p, re_z)
                        return orig_write_bytes(self_p, data)
                    return _wrapped

                for mode in ("tail", "trunc", "aux"):
                    with mock.patch.object(Path, "write_bytes", _make_corrupt_writer(mode)):
                        with self.assertRaises(RuntimeError, msg=f"MSBT readback should catch {mode}"):
                            mp.build_mod(van, msg_proj, out_msbt)
                    self.assertEqual(msbt_sentinel.read_bytes(), b"KEEP_ME")

                # Uncorrupted build succeeds cleanly
                counts_m = mp.build_mod(van, msg_proj, out_msbt)
                self.assertEqual(counts_m["msg"], 1)
                self.assertFalse(msbt_sentinel.exists())

    def test_r2_symlink_dotdot_and_atomic_commit_tmp_symlink(self) -> None:
        """Round 2 P1-01 & P1-02: symlink+`..` path resolution and exclusive mkstemp temp/rollback files."""
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = t / "van"
            (van / "GameData").mkdir(parents=True)
            (van / "Msg").mkdir(parents=True)
            van_msg_sentinel = van / "Msg" / "keep.txt"
            van_msg_sentinel.write_bytes(b"VAN_MSG_KEEP")
            van_victim = van / "GameData" / "victim.bin"
            van_victim.write_bytes(b"VAN_ORIG")

            proj = t / "proj"
            (proj / "patches" / "gamedata").mkdir(parents=True)
            (proj / "assets" / "romfs" / "Custom").mkdir(parents=True)
            (proj / "assets" / "romfs" / "Custom" / "x.bin").write_bytes(b"NEW_X")

            # P1-01: link -> van/GameData, then link/../Msg resolves to van/Msg and MUST be rejected
            link = t / "link"
            link.symlink_to(van / "GameData")
            with self.assertRaises(ValueError):
                mp.build_mod(van, proj, link / ".." / "Msg")
            self.assertEqual(van_msg_sentinel.read_bytes(), b"VAN_MSG_KEEP")

            # Non-overlapping sibling reached via link/../out_ok still succeeds
            counts_ok = mp.build_mod(van, proj, link / ".." / "out_ok")
            self.assertEqual(counts_ok["assets"], 1)
            self.assertEqual((van / "out_ok" / "Custom" / "x.bin").read_bytes(), b"NEW_X")

            # P1-02: predictable .tmp-{pid} symlink MUST NOT be followed during clean=False build
            out_nc = t / "out_nc"
            (out_nc / "Custom").mkdir(parents=True)
            decoy_tmp = out_nc / "Custom" / f".x.bin.tmp-{os.getpid()}"
            decoy_tmp.symlink_to(van_victim)
            counts_nc = mp.build_mod(van, proj, out_nc, clean=False)
            self.assertEqual(counts_nc["assets"], 1)
            self.assertEqual(van_victim.read_bytes(), b"VAN_ORIG")
            out_x = out_nc / "Custom" / "x.bin"
            self.assertFalse(out_x.is_symlink())
            self.assertTrue(out_x.is_file())
            self.assertEqual(out_x.read_bytes(), b"NEW_X")

            # P1-02: predictable .rb-{pid} symlink MUST NOT be followed during atomic_commit_files rollback
            commit_dir = t / "commit_dir"
            commit_dir.mkdir()
            f1 = commit_dir / "f1.bin"
            f2 = commit_dir / "f2.bin"
            f1.write_bytes(b"OLD1")
            decoy_rb = commit_dir / f".f1.bin.rb-{os.getpid()}"
            decoy_rb.symlink_to(van_victim)

            real_replace = os.replace
            calls = {"n": 0}

            def _fail_second_replace(src, dst):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("injected replace failure")
                return real_replace(src, dst)

            with mock.patch("mod_project.os.replace", side_effect=_fail_second_replace):
                with self.assertRaisesRegex(RuntimeError, "injected replace failure"):
                    mp.atomic_commit_files([(f1, b"NEW1"), (f2, b"NEW2")])
            self.assertEqual(van_victim.read_bytes(), b"VAN_ORIG")
            self.assertFalse(f1.is_symlink())
            self.assertEqual(f1.read_bytes(), b"OLD1")
            self.assertFalse(f2.exists())


if __name__ == "__main__":
    unittest.main()
