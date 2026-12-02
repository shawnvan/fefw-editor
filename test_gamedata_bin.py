"""Unit tests for gamedata_bin.py, msbt.py, mod_project.py, and mod_tool.py."""
from __future__ import annotations

import copy
import json
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
