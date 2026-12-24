"""Comprehensive unit + real-Tk acceptance suite for Phase 1 Global Reference Query.

Covers all 6 acceptance groups in GOAL_GLOBAL_REF.md §5:
1. Real local anchors (IID_木製の剣, IID_鉄の剣, IID_錬成石), 6 entity classes,
   exact token boundaries, Growth.bin unprefixed tokens, MSBT reverse lookup,
   AID 2-hop, G0 naming links, and Gmap/Data.bin skipped_files.
2. 3-layer overlay (memory > mod > vanilla; RomFS & G0 layouts), per-file
   incremental refresh proof, zero disk writes, zero dirty-flag mutation.
3. All 6 jump routes + browse Mod-effective resolution & >2000-row jump.
4. Background build cancellation, stale-result discard & GlobalRefWindow lifecycle.
5. Real-Tk smoke for 5 editor shortcut buttons, inline Treeviews, job refs_tree
   browse jump, and unapplied-draft guard cancel (stubbing all expected modals).
6. Real full-build, incremental-refresh, and high-volume render timings.
"""
from __future__ import annotations

import ast
import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import mod_ref_index as mri
import mod_ref_ui as mru
import mod_viewer as mv
import person_config as pc

HERE = Path(__file__).resolve().parent
GAMEDATA = HERE / "GameData"
CNZH = HERE / "CNzh"


def _has_local_gamedata() -> bool:
    return (
        GAMEDATA.is_dir()
        and (GAMEDATA / "Item.bin").is_file()
        and (GAMEDATA / "Skill.bin").is_file()
        and (GAMEDATA / "Job.bin").is_file()
        and (GAMEDATA / "Person.bin").is_file()
        and (GAMEDATA / "Growth.bin").is_file()
        and (CNZH / "Item.msbt.zst").is_file()
    )


def _fail_unexpected_modal(name: str):
    def _raiser(*args, **kwargs):
        raise AssertionError(f"Unexpected modal dialog {name}: args={args!r} kwargs={kwargs!r}")
    return _raiser


def _make_mini_vanilla(root: Path) -> Path:
    gd = root / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for fn in (
        "Item.bin",
        "Skill.bin",
        "Job.bin",
        "Person.bin",
        "Growth.bin",
        "Legion.bin",
        "AssetTable.bin",
        "Profile.bin",
        "Reliance.bin",
        "Costume.bin",
        "BattleField.bin",
        "Terrain.bin",
    ):
        src = GAMEDATA / fn
        if src.is_file():
            shutil.copy2(src, gd / fn)
    (gd / "Dispos").mkdir(parents=True, exist_ok=True)
    for disp_fn in ("Dummy.bin", "SC00_01.bin"):
        src = GAMEDATA / "Dispos" / disp_fn
        if src.is_file():
            shutil.copy2(src, gd / "Dispos" / disp_fn)
    msg_dir = root / "CNzh"
    msg_dir.mkdir(parents=True, exist_ok=True)
    for mf in (
        "Item.msbt.zst",
        "Skill.msbt.zst",
        "Job.msbt.zst",
        "Ride.msbt.zst",
        "Person.msbt.zst",
        "Roster.msbt.zst",
        "Legion.msbt.zst",
        "BattleTitle.msbt.zst",
        "Terrain.msbt.zst",
    ):
        src = CNZH / mf
        if src.is_file():
            shutil.copy2(src, msg_dir / mf)
    return root


def _find_first_button_with_text(widget: tk.Misc, target_text: str):
    for child in widget.winfo_children():
        if child.winfo_class() in ("TButton", "Button"):
            try:
                if child.cget("text") == target_text:
                    return child
            except tk.TclError:
                pass
        found = _find_first_button_with_text(child, target_text)
        if found is not None:
            return found
    return None


def _count_hits(hits: tuple[mri.RefHit, ...], *, file_rel: str | None = None, file_prefix: str | None = None, table: str | None = None, field: str | None = None) -> int:
    n = 0
    for h in hits:
        if file_rel is not None and h.file_rel != file_rel:
            continue
        if file_prefix is not None and not h.file_rel.startswith(file_prefix):
            continue
        if table is not None and h.table != table:
            continue
        if field is not None and h.field != field:
            continue
        n += 1
    return n


def _wait_for_app_ref_build(app: mv.ModViewerApp, timeout_s: float = 20.0) -> mri.GlobalRefSnapshot:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.update()
        mgr = app.get_ref_index_manager()
        if not app._ref_building and mgr.snapshot is not None:
            app.update()
            return mgr.snapshot
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for background ref index build")


# ---------------------------------------------------------------------------
# Group 1: Headless check, real anchors, 6 entity classes & special links
# ---------------------------------------------------------------------------

class TestGroup1RealAnchorsAndEngine(unittest.TestCase):
    _shared_mgr: mri.GlobalRefIndexManager | None = None
    _shared_snap: mri.GlobalRefSnapshot | None = None
    _full_build_ms: float = 0.0

    @classmethod
    def setUpClass(cls) -> None:
        if not _has_local_gamedata():
            return
        mgr = mri.GlobalRefIndexManager(HERE, None)
        snap = mgr.build(force_full=True)
        cls._shared_mgr = mgr
        cls._shared_snap = snap
        cls._full_build_ms = snap.stats.last_build_ms
        print(
            f"\n[PERF] Full GameData build: {snap.stats.last_build_ms:.1f} ms "
            f"(bins={snap.stats.parsed_bin_count}, msbt={snap.stats.msbt_count}, "
            f"skipped={snap.stats.skipped_count}, entities={snap.stats.entity_count})"
        )

    def test_mod_ref_index_has_zero_tk_imports(self) -> None:
        src = (HERE / "mod_ref_index.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        bad: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "tkinter" or alias.name.startswith("tkinter.") or alias.name == "_tkinter":
                        bad.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "tkinter" or mod.startswith("tkinter.") or mod == "_tkinter":
                    bad.append(mod)
        self.assertEqual(bad, [], f"mod_ref_index.py must not import tkinter: {bad}")

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_skipped_files_records_gmap_data_bin(self) -> None:
        snap = self._shared_snap
        assert snap is not None
        skipped_rels = {s.file_rel for s in snap.skipped_files}
        self.assertIn("Gmap/Data.bin", skipped_rels)
        self.assertGreaterEqual(snap.stats.parsed_bin_count, 300)

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_anchor_wooden_sword(self) -> None:
        snap = self._shared_snap
        assert snap is not None
        res = snap.query_entity("IID_木製の剣")
        self.assertIsNotNone(res.entity)
        self.assertEqual(res.entity.entity_type, "IID")

        # Forward checks
        fwd_pairs = {(h.field, h.value_preview) for h in res.forward}
        self.assertIn(("錬成先", "IID_木製の剣＋１"), fwd_pairs)
        self.assertIn(("錬成素材", "IID_錬成石"), fwd_pairs)
        self.assertIn(("修理素材", "IID_錬成石"), fwd_pairs)
        self.assertIn(("名前", "MIID_WoodSword"), fwd_pairs)
        self.assertIn(("ヘルプ", "MIID_H_WoodSword1"), fwd_pairs)
        self.assertIn(("アセットフラグ", "AID_木製の剣"), fwd_pairs)
        self.assertTrue(any(h.field == "装備スキル" and "SID_剣スキル" in h.value_preview for h in res.forward))
        # AID 2-hop -> AssetTable.bin
        self.assertTrue(
            any(h.via_aid == "AID_木製の剣" and h.file_rel == "AssetTable.bin" for h in res.forward),
            "Expected 2-hop AID_木製の剣 -> AssetTable.bin link",
        )

        # Shared MSBT checks
        name_shared = [h for h in res.shared if h.msbt_key == "MIID_WoodSword"]
        help_shared = [h for h in res.shared if h.msbt_key == "MIID_H_WoodSword1"]
        self.assertEqual(len(name_shared), 10)
        self.assertEqual(len(help_shared), 6)
        self.assertEqual(len(snap.find_msbt_users("MIID_WoodSword")), 11)
        self.assertEqual(len(snap.find_msbt_users("MIID_H_WoodSword1")), 7)

        # Reverse checks (exact counts verified against real GameData)
        rev = res.reverse
        self.assertEqual(_count_hits(rev, file_rel="Person.bin", table="個人", field="初期アイテム"), 13)
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="店", field="アイテム"), 7)
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="抽選", field="アイテム"), 2)
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/", table="配置", field="アイテム１"), 11)
        self.assertEqual(_count_hits(rev, file_rel="Job.bin", table="兵種", field="CC表示武器"), 1)
        self.assertEqual(_count_hits(rev, file_rel="JobIntro.bin", table="兵種グループ", field="武器"), 1)
        self.assertEqual(_count_hits(rev, file_rel="Subquest.bin", table="サブクエスト", field="アイテム"), 1)
        self.assertEqual(_count_hits(rev, file_rel="Facility.bin", table="訓練場", field="武器"), 1)
        self.assertEqual(_count_hits(rev, file_rel="CmdBtl.bin", table="パーティメンバー", field="装備"), 2)
        self.assertEqual(_count_hits(rev, file_prefix="HubDispos/", field="装備"), 19)
        self.assertEqual(_count_hits(rev, file_rel="Growth.bin", table="成長リスト"), 14)

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_anchor_iron_sword_and_exact_token_boundary(self) -> None:
        snap = self._shared_snap
        assert snap is not None
        res = snap.query_entity("IID_鉄の剣")
        rev = res.reverse
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/"), 255)
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/", field="アイテム１"), 216)
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/", field="アイテム２"), 14)
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/", field="アイテム３"), 20)
        self.assertEqual(_count_hits(rev, file_prefix="Dispos/", field="アイテム４"), 5)
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="店", field="アイテム"), 15)
        self.assertEqual(_count_hits(rev, file_rel="Legion.bin", table="軍団兵", field="装備"), 8)
        self.assertEqual(_count_hits(rev, file_rel="Reliance.bin", table="スカウト", field="必要アイテム"), 4)
        self.assertEqual(_count_hits(rev, file_rel="Growth.bin", table="自動成長付与アイテム"), 2)
        self.assertEqual(_count_hits(rev, file_rel="Person.bin", table="個人", field="初期アイテム"), 1)

        # Exact boundary: none of the reverse hits may come solely from IID_鉄の剣＋１
        for h in rev:
            self.assertNotEqual(h.value_preview.strip(), "IID_鉄の剣＋１")
            if h.file_rel == "Growth.bin" and h.table == "成長リスト":
                self.assertEqual(h.value_preview, "鉄の剣")
            elif h.value_preview.startswith("IID_"):
                self.assertTrue(
                    "IID_鉄の剣" in [p.strip().lstrip("!") for p in h.value_preview.split(",")],
                    f"Unexpected token match: {h}",
                )

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_anchor_forging_stone_and_dlc_tables(self) -> None:
        snap = self._shared_snap
        assert snap is not None
        res = snap.query_entity("IID_錬成石")
        rev = res.reverse
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="アイテム", field="修理素材"), 182)
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="アイテム", field="錬成素材"), 87)
        self.assertEqual(_count_hits(rev, file_rel="Item_P0.bin", table="アイテム", field="修理素材"), 12)
        self.assertEqual(_count_hits(rev, file_rel="Subquest.bin", table="サブクエスト", field="アイテム"), 1)
        self.assertEqual(_count_hits(rev, file_rel="Subquest.bin", table="サブクエスト", field="納品アイテム"), 2)
        self.assertEqual(_count_hits(rev, file_rel="Person.bin", table="難易度差分", field="障壁アイテム"), 8)
        self.assertEqual(_count_hits(rev, file_rel="Person.bin", table="難易度差分", field="障壁アイテム#2"), 8)
        self.assertEqual(_count_hits(rev, file_rel="Person.bin", table="難易度差分", field="障壁アイテム#3"), 8)
        self.assertEqual(_count_hits(rev, file_rel="Dungeon.bin"), 38)
        self.assertEqual(_count_hits(rev, file_rel="GmapCommand.bin"), 20)
        self.assertEqual(_count_hits(rev, file_rel="Hub.bin"), 10)
        self.assertEqual(_count_hits(rev, file_rel="Item.bin", table="抽選", field="アイテム"), 5)

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_all_six_entity_classes_search_and_growth_unprefixed_jid(self) -> None:
        snap = self._shared_snap
        assert snap is not None
        present_types = {e.entity_type for e in snap.entities.values()}
        self.assertEqual(present_types, set(mri.ENTITY_TYPES))

        # Chinese + ID mixed fuzzy search
        wood_hits = snap.search_entities("木製", "IID")
        self.assertTrue(any(e.entity_id == "IID_木製の剣" for e in wood_hits))
        zh_hits = snap.search_entities("木制剑", "IID")
        self.assertTrue(any(e.entity_id == "IID_木製の剣" for e in zh_hits))

        # Growth.bin unprefixed JID token (e.g. JID_軽騎兵 from GLID_カイ)
        job_res = snap.query_entity("JID_軽騎兵")
        self.assertTrue(
            any(h.file_rel == "Growth.bin" and h.table == "成長リスト" and h.value_preview == "軽騎兵" for h in job_res.reverse),
            "Expected unprefixed Growth.bin JID token hit for JID_軽騎兵",
        )


# ---------------------------------------------------------------------------
# Group 2: 3-layer overlay (RomFS & G0), incremental refresh & read-only proof
# ---------------------------------------------------------------------------

class TestGroup2OverlayAndIncrementalRefresh(unittest.TestCase):
    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_three_layer_overlay_add_modify_delete_and_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            van = _make_mini_vanilla(tmp / "vanilla")
            mod_romfs = tmp / "my_mod" / "romfs"
            mod_gd = mod_romfs / "GameData"
            mod_gd.mkdir(parents=True)

            # Layer 2 (Mod disk): modify Item.bin (add a shop reference to IID_木製の剣 -> IID_鉄の剣)
            item_bf = gb.read_bin(van / "GameData" / "Item.bin")
            wood = next(r for r in item_bf.table("アイテム").rows if r.key == "IID_木製の剣")
            wood.values["錬成先"] = "IID_鉄の剣"
            mod_item_bytes = gb.write_bin(item_bf)
            mod_item_path = mod_gd / "Item.bin"
            mod_item_path.write_bytes(mod_item_bytes)
            orig_mtime = mod_item_path.stat().st_mtime_ns

            # Layer 3 (In-memory clean session first -> must NOT be labeled memory!)
            iss = ic.ItemConfigSession(van, mod_romfs)
            mgr = mri.GlobalRefIndexManager(
                van,
                mod_romfs,
                session_provider=lambda: mri.LoadedSessionsSnapshot(item_skill_session=iss),
            )
            snap1 = mgr.build(force_full=True)
            res1 = snap1.query_entity("IID_木製の剣")
            self.assertEqual(res1.entity.source_layer, "mod")
            self.assertTrue(any(h.field == "錬成先" and h.value_preview == "IID_鉄の剣" and h.source_layer == "mod" for h in res1.forward))

            # Verify zero full rescan on no-op incremental refresh
            before_parses = mgr.file_parse_count
            snap_noop = mgr.refresh()
            self.assertEqual(mgr.file_parse_count, before_parses)
            self.assertEqual(snap_noop.stats.build_mode, "incremental")
            self.assertEqual(snap_noop.stats.last_refresh_files, ())

            # Now mutate ONLY Item.bin in memory (dirty!) -> overrides mod disk & masks old value
            w_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_木製の剣")
            iss.update_item_row(w_idx, {"錬成先": "IID_鋼の剣", "修理素材": ""})
            before_parses = mgr.file_parse_count
            snap2 = mgr.refresh()
            self.assertEqual(snap2.stats.build_mode, "incremental")
            self.assertEqual(snap2.stats.last_refresh_files, ("Item.bin",))
            self.assertEqual(mgr.file_parse_count - before_parses, 1)

            res2 = snap2.query_entity("IID_木製の剣")
            self.assertEqual(res2.entity.source_layer, "memory")
            fwd_forge = [h for h in res2.forward if h.field == "錬成先"]
            self.assertEqual(len(fwd_forge), 1)
            self.assertEqual(fwd_forge[0].value_preview, "IID_鋼の剣")
            self.assertEqual(fwd_forge[0].source_layer, "memory")
            # Old 修理素材 deleted in memory -> masked
            self.assertFalse(any(h.field == "修理素材" for h in res2.forward))

            # Zero disk writes & session dirty state untouched
            self.assertEqual(mod_item_path.read_bytes(), mod_item_bytes)
            self.assertEqual(mod_item_path.stat().st_mtime_ns, orig_mtime)
            self.assertTrue(iss._item_dirty)

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_g0_layout_and_g0_convention_links(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            van = _make_mini_vanilla(tmp / "vanilla")
            g0_pack = tmp / "g0_mod"
            g0_gd = g0_pack / "g0-data" / "GameData"
            g0_gd.mkdir(parents=True)

            # Add synthetic G0 convention item IID_G0_Legion_<LID> & IID_G0_Recruit_TestHero
            item_bf = gb.read_bin(van / "GameData" / "Item.bin")
            legion_bf = gb.read_bin(van / "GameData" / "Legion.bin")
            sample_lid = next(r.key for r in legion_bf.table("軍団兵").rows if r.key.startswith("LID_") and r.key != "LID_無し")
            tmpl = copy.deepcopy(item_bf.table("アイテム").rows[0])
            tmpl.key = f"IID_G0_Legion_{sample_lid}"
            tmpl.idx = len(item_bf.table("アイテム").rows)
            item_bf.table("アイテム").rows.append(tmpl)

            person_bf = gb.read_bin(van / "GameData" / "Person.bin")
            p_tmpl = copy.deepcopy(person_bf.table("個人").rows[0])
            p_tmpl.key = "PID_G0_Recruit_TestHero"
            p_tmpl.idx = len(person_bf.table("個人").rows)
            person_bf.table("個人").rows.append(p_tmpl)

            rec_tmpl = copy.deepcopy(item_bf.table("アイテム").rows[0])
            rec_tmpl.key = "IID_G0_Recruit_TestHero"
            rec_tmpl.idx = len(item_bf.table("アイテム").rows)
            item_bf.table("アイテム").rows.append(rec_tmpl)

            (g0_gd / "Item.bin").write_bytes(gb.write_bin(item_bf))
            (g0_gd / "Person.bin").write_bytes(gb.write_bin(person_bf))

            mgr = mri.GlobalRefIndexManager(van, g0_pack)
            snap = mgr.build(force_full=True)
            l_res = snap.query_entity(f"IID_G0_Legion_{sample_lid}")
            self.assertTrue(any(h.field == "G0命名约定" and h.row_key == sample_lid for h in l_res.forward))
            r_res = snap.query_entity("IID_G0_Recruit_TestHero")
            self.assertTrue(any(h.field == "G0命名约定" and h.row_key == "PID_G0_Recruit_TestHero" for h in r_res.forward))
            p_res = snap.query_entity("PID_G0_Recruit_TestHero")
            self.assertTrue(any(h.field == "G0命名约定" and h.row_key == "IID_G0_Recruit_TestHero" for h in p_res.reverse))

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_single_file_incremental_refresh_on_real_corpus(self) -> None:
        mgr = mri.GlobalRefIndexManager(HERE, None)
        full_snap = mgr.build(force_full=True)
        before_parses = mgr.file_parse_count

        # Simulate a single-file live edit via a fake ItemConfigSession wrapper
        item_bf = gb.read_bin(GAMEDATA / "Item.bin")
        class _MiniItemSess:
            def __init__(self, bf):
                self.cur_bf = bf
                self.cur_legion_bf = None
                self.cur_skill_bf = None
                self._item_dirty = True
                self._legion_dirty = False
                self._skill_dirty = False
                self._msg_dirty = False
                self._skill_msg_dirty = False
                self.item_msg_doc = None
                self.skill_msg_doc = None
                self._session_rev = 1

        sess = _MiniItemSess(item_bf)
        mgr._session_provider = lambda: mri.LoadedSessionsSnapshot(item_skill_session=sess)
        inc_snap = mgr.refresh()
        delta = mgr.file_parse_count - before_parses
        print(
            f"[PERF] Single-file incremental refresh (Item.bin on {full_snap.stats.parsed_bin_count} bins): "
            f"{inc_snap.stats.last_refresh_ms:.1f} ms (parsed_delta={delta}, files={inc_snap.stats.last_refresh_files})"
        )
        self.assertEqual(inc_snap.stats.build_mode, "incremental")
        self.assertEqual(inc_snap.stats.last_refresh_files, ("Item.bin",))
        self.assertEqual(delta, 1)


# ---------------------------------------------------------------------------
# Group 4 (headless part): Cancellation & stale result discard
# ---------------------------------------------------------------------------

class TestGroup4AsyncCancellation(unittest.TestCase):
    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_async_cancel_and_stale_generation_discard(self) -> None:
        mgr = mri.GlobalRefIndexManager(HERE, None)
        results: list[tuple[int, mri.GlobalRefSnapshot | None, BaseException | None]] = []
        done_ev = threading.Event()

        def _cb1(snap, gen, err):
            results.append((gen, snap, err))

        def _cb2(snap, gen, err):
            results.append((gen, snap, err))
            done_ev.set()

        g1 = mgr.start_async_build(_cb1, force_full=True)
        # Immediately supersede with g2 -> g1 must be cancelled / discarded
        g2 = mgr.start_async_build(_cb2, force_full=True)
        self.assertGreater(g2, g1)
        self.assertTrue(done_ev.wait(timeout=20.0), "Second async build did not complete")
        time.sleep(0.2)
        self.assertIsNotNone(mgr.snapshot)
        self.assertEqual(mgr.snapshot.generation, g2)
        g1_snaps = [s for g, s, _e in results if g == g1 and s is not None]
        self.assertEqual(g1_snaps, [])

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_job_msbt_in_memory_overlay_and_consecutive_edits(self) -> None:
        """P2-01: JobConfigSession.cur_msg_doc dirty edits (name, help, consecutive) enter the index."""
        with tempfile.TemporaryDirectory() as td:
            van = _make_mini_vanilla(Path(td) / "vanilla")
            js = jc.JobConfigSession(van, None)
            mgr = mri.GlobalRefIndexManager(
                van,
                None,
                session_provider=lambda: mri.LoadedSessionsSnapshot(job_session=js),
            )
            snap0 = mgr.build(force_full=True)
            self.assertEqual(snap0.get_entity("JID_兵士").name_zh, "士兵")

            # Edit name
            js.set_job_text("JID_兵士", "名前", "测试新兵种")
            self.assertTrue(js.dirty_msg)
            snap1 = mgr.refresh()
            rec1 = snap1.get_entity("JID_兵士")
            self.assertEqual(rec1.name_zh, "测试新兵种")
            self.assertEqual(snap1.msbt_sources.get(rec1.name_key), "memory")

            # Consecutive edit on name + help
            js.set_job_text("JID_兵士", "名前", "测试新兵种二")
            js.set_job_text("JID_兵士", "ヘルプ", "内存覆盖说明文本")
            snap2 = mgr.refresh()
            rec2 = snap2.get_entity("JID_兵士")
            self.assertEqual(rec2.name_zh, "测试新兵种二")
            self.assertIn("内存覆盖说明文本", rec2.help_preview)

            # Revert back to vanilla -> clean Job.msbt.zst falls back cleanly
            js.restore_job_vanilla("JID_兵士", revert_shared_text=True)
            snap3 = mgr.refresh()
            self.assertEqual(snap3.get_entity("JID_兵士").name_zh, "士兵")

    def test_standalone_import_without_circular_error(self) -> None:
        """GLM P3: importing mod_ref_index as the very first project module must succeed."""
        proc = subprocess.run(
            [sys.executable, "-c", "import mod_ref_index; print('OK')"],
            cwd=str(HERE),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        self.assertIn("OK", proc.stdout)

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_live_fragment_extraction_error_is_recorded_in_skipped_files(self) -> None:
        """GLM P3: broken in-memory BinFile is skipped safely instead of raising unhandled error."""
        class _BrokenSess:
            cur_bf = object()
            cur_legion_bf = None
            cur_skill_bf = None
            _item_dirty = True
            _legion_dirty = False
            _skill_dirty = False
            _msg_dirty = False
            _skill_msg_dirty = False
            item_msg_doc = None
            skill_msg_doc = None
            _session_rev = 99

        with tempfile.TemporaryDirectory() as td:
            van = _make_mini_vanilla(Path(td) / "vanilla")
            mgr = mri.GlobalRefIndexManager(
                van,
                None,
                session_provider=lambda: mri.LoadedSessionsSnapshot(item_skill_session=_BrokenSess()),
            )
            snap = mgr.build(force_full=True)
            self.assertTrue(any(s.file_rel == "Item.bin" for s in snap.skipped_files))

    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_full_corpus_tk_render_filter_and_left_pane_focus(self) -> None:
        """GLM P2-3 & P2-4: real 305-bin benchmark, non-empty filter, 6-class left-pane focus & detail reset."""
        mgr = mri.GlobalRefIndexManager(HERE, None)
        snap = mgr.build(force_full=True)
        iron_res = snap.query_entity("IID_鉄の剣")
        self.assertEqual(_count_hits(iron_res.reverse, file_prefix="Dispos/"), 255)
        self.assertGreaterEqual(len(iron_res.all_hits), 350)

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        try:
            from mod_ui_theme import THEMES
            bf = mru.GlobalRefBrowserFrame(root, dict(THEMES["dark"]))
            bf.pack(fill="both", expand=True)
            bf.apply_snapshot(snap)
            root.update()

            # Count label must show truncation total (600 / N) under ALL
            self.assertIn("/", bf._entity_count_lbl.cget("text"))

            # Real full-corpus render + non-empty filter timing on IID_鉄の剣
            t0 = time.perf_counter()
            bf.focus_entity("IID_鉄の剣")
            root.update()
            render_ms = (time.perf_counter() - t0) * 1000.0
            total_hits = len(bf._hit_by_iid)
            self.assertGreater(total_hits, 250)

            sample_dispos = next(h for h in iron_res.reverse if h.file_rel.startswith("Dispos/"))
            filter_tok = Path(sample_dispos.file_rel).stem[:4]
            t1 = time.perf_counter()
            bf._tree_query.set(filter_tok)
            bf._render_ref_tree()
            root.update()
            filter_ms = (time.perf_counter() - t1) * 1000.0
            filtered_hits = len(bf._hit_by_iid)
            self.assertGreater(filtered_hits, 0)
            self.assertLess(filtered_hits, total_hits)
            print(
                f"[PERF] Full-corpus Tk IID_鉄の剣 (total={total_hits}, dispos=255): "
                f"render={render_ms:.1f} ms, filter={filter_tok!r}({filtered_hits} hits)={filter_ms:.1f} ms"
            )
            bf._tree_query.set("")
            bf._render_ref_tree()

            # Right-pane stale detail resets when switching entity
            first_hid = next(iter(bf._hit_by_iid.keys()))
            bf.ref_tree.selection_set(first_hid)
            bf._on_ref_select()
            self.assertEqual(str(bf._jump_btn.cget("state")), "normal")
            bf.focus_entity("IID_木製の剣")
            self.assertEqual(str(bf._jump_btn.cget("state")), "disabled")
            self.assertEqual(bf.detail_text.get("1.0", "end-1c").strip(), "")

            # GLM P2-3: focus_entity selects ALL 6 entity classes in the left entity_tree
            sample_lid = next(e.entity_id for e in snap.entities.values() if e.entity_type == "LID")
            sample_aid = next(e.entity_id for e in snap.entities.values() if e.entity_type == "AID")
            for eid in ("IID_木製の剣", "SID_剣スキル", "PID_カイ", "JID_闘士", sample_lid, sample_aid):
                bf.focus_entity(eid)
                root.update()
                self.assertTrue(bf.entity_tree.exists(eid), f"{eid} missing from left entity_tree")
                self.assertEqual(bf.entity_tree.selection(), (eid,), f"{eid} not selected in left entity_tree")
        finally:
            root.destroy()


# ---------------------------------------------------------------------------
# Groups 3, 4 (Tk), 5, 6: Real-Tk routing, lifecycle, inline trees & timings
# ---------------------------------------------------------------------------

class TestGroups3456RealTkIntegration(unittest.TestCase):
    @unittest.skipUnless(_has_local_gamedata(), "Local GameData fixtures missing")
    def test_all_jump_routes_floating_window_inline_trees_draft_guards_and_render_perf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            van = _make_mini_vanilla(tmp / "vanilla")
            # Copy AssetTable.bin for >2000-row browse test if present
            if (GAMEDATA / "AssetTable.bin").is_file():
                shutil.copy2(GAMEDATA / "AssetTable.bin", van / "GameData" / "AssetTable.bin")

            mod_romfs = tmp / "active_mod" / "romfs"
            mod_gd = mod_romfs / "GameData"
            mod_gd.mkdir(parents=True)
            # Mod-effective AssetTable/JobIntro override + Mod-only custom bin
            job_intro_src = GAMEDATA / "JobIntro.bin"
            if job_intro_src.is_file():
                shutil.copy2(job_intro_src, van / "GameData" / "JobIntro.bin")
                ji_bf = gb.read_bin(job_intro_src)
                mod_ji_bytes = gb.write_bin(ji_bf)
                (mod_gd / "JobIntro.bin").write_bytes(mod_ji_bytes)
            shutil.copy2(van / "GameData" / "Legion.bin", mod_gd / "CustomOnlyMod.bin")

            try:
                app = mv.ModViewerApp(vanilla_dir=van, mod_dir=mod_romfs, initial_mode="ref_query")
                app.withdraw()
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                snap = _wait_for_app_ref_build(app)
                self.assertIsNotNone(snap)

                # --- Group 6: High-volume IID_鉄の剣 render & filter timing ---
                rf = app._ref_query_frame
                assert rf is not None
                t0 = time.perf_counter()
                rf.focus_entity("IID_鉄の剣")
                app.update()
                render_ms = (time.perf_counter() - t0) * 1000.0
                t1 = time.perf_counter()
                rf._tree_query.set("SC00")
                rf._render_ref_tree()
                app.update()
                filter_ms = (time.perf_counter() - t1) * 1000.0
                rf._tree_query.set("")
                rf._render_ref_tree()
                print(f"[PERF] Real-Tk IID_鉄の剣 render={render_ms:.1f} ms, filter='SC00'={filter_ms:.1f} ms")

                # --- Cold-start fallback pre-check (GLM P3): skip loading heavy editors ---
                self.assertIsNone(app._map_editor)
                self.assertTrue(
                    app.open_reference_target(
                        mri.RefJumpTarget("map_edit", "unit", "", "Dispos/Dummy.bin", "配置", "", "", 0, dispos_name="Dummy")
                    )
                )
                self.assertEqual(app._mode.get(), "browse")
                self.assertIsNone(app._map_editor)
                self.assertIsNone(app._person_editor)
                self.assertTrue(
                    app.open_reference_target(
                        mri.RefJumpTarget("person_edit", "growth", "GLID_NON_EXISTENT_999", "Growth.bin", "成長リスト", "GLID_NON_EXISTENT_999")
                    )
                )
                self.assertEqual(app._mode.get(), "browse")
                self.assertIsNone(app._person_editor)

                # --- Group 4: Floating window open / reuse / close-reopen / theme sync ---
                app.open_global_ref_query("IID_木製の剣", popout=True)
                app.update()
                win1 = app._ref_window
                self.assertIsNotNone(win1)
                win1.withdraw()
                app.open_global_ref_query("IID_鉄の剣", popout=True)
                self.assertIs(app._ref_window, win1)  # Reused, not duplicated
                app._theme_key.set("dark")
                with mock.patch("mod_viewer.save_ui_settings"):
                    app._apply_appearance()
                app.update()
                win1._handle_close()
                self.assertIsNone(app._ref_window)
                app.open_global_ref_query("IID_木製の剣", popout=True)
                app.update()
                win2 = app._ref_window
                self.assertIsNotNone(win2)
                win2.withdraw()

                # --- Group 3: All 6 jump routes ---
                # 3a. item_edit: item, shop, lottery, legion (fallback to browse when no IID_G0_Legion_)
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("item_edit", "item", "IID_木製の剣")))
                self.assertEqual(app._mode.get(), "item_edit")
                self.assertEqual(app._item_editor._subview.get(), "items")
                self.assertEqual(
                    app._item_editor.session.items_table().rows[app._item_editor._cur_item_idx].key,
                    "IID_木製の剣",
                )

                shop_tbl = app._item_editor.session.shops_table()
                shop_grp = shop_tbl.groups[0].name
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("item_edit", "shop", "", "Item.bin", "店", shop_grp, "", 0)))
                for _ in range(3):
                    app.update()
                self.assertEqual(app._item_editor._subview.get(), "shops")
                self.assertEqual(app._item_editor._cur_shop_group, shop_grp)
                self.assertEqual(app._item_editor._cur_shop_idx, 0)
                self.assertEqual(app._item_editor.shop_item_tree.selection(), ("S:0",))

                lot_tbl = app._item_editor.session.lottery_table()
                lot_grp = lot_tbl.groups[0].name
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("item_edit", "lottery", "", "Item.bin", "抽選", lot_grp, "", 0)))
                for _ in range(3):
                    app.update()
                self.assertEqual(app._item_editor._subview.get(), "lottery")
                self.assertEqual(app._item_editor._cur_lot_group, lot_grp)
                self.assertEqual(app._item_editor._cur_lot_idx, 0)
                self.assertEqual(app._item_editor.lot_item_tree.selection(), ("L:0",))

                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("item_edit", "legion", "LID_ダグザ衛兵隊D", "Legion.bin", "軍団兵", "", "LID_ダグザ衛兵隊D", 1)))
                self.assertEqual(app._mode.get(), "browse")  # No IID_G0_Legion_* -> fallback browse

                # 3b. skill_edit: skill & blessing
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("skill_edit", "skill", "SID_剣スキル")))
                self.assertEqual(app._mode.get(), "skill_edit")
                self.assertEqual(app._skill_editor._subview.get(), "skills")
                self.assertEqual(
                    app._skill_editor.session.skill_table().rows[app._skill_editor._cur_skill_idx].key,
                    "SID_剣スキル",
                )
                bl_key = app._skill_editor.session.skill_blessing_table().rows[1].key
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("skill_edit", "blessing", bl_key, "Skill.bin", "加護", "", bl_key)))
                self.assertEqual(app._skill_editor._subview.get(), "blessings")
                self.assertEqual(app._skill_editor._cur_blessing_key, bl_key)

                # 3c. job_edit: job, ride, support
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("job_edit", "job", "JID_闘士")))
                self.assertEqual(app._mode.get(), "job_edit")
                self.assertEqual(app._job_editor._cur_jid, "JID_闘士")
                ride_key = app._job_editor.session.all_ride_ids()[0]
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("job_edit", "ride", ride_key, "Job.bin", "乗り物", "", ride_key)))
                self.assertEqual(app._job_editor._cur_ride_id, ride_key)
                sup_grp = app._job_editor.session.support_group_names()[0]
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("job_edit", "support", sup_grp, "Job.bin", "支援効果", sup_grp)))
                self.assertEqual(app._job_editor._cur_support_group, sup_grp)

                # 3d. person_edit: person, growth (with owner) & growth fallback
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("person_edit", "person", "PID_カイ")))
                self.assertEqual(app._mode.get(), "person_edit")
                self.assertEqual(app._person_editor._cur_pid, "PID_カイ")
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("person_edit", "growth", "GLID_カイ", "Growth.bin", "成長リスト", "GLID_カイ")))
                self.assertEqual(app._mode.get(), "person_edit")
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("person_edit", "growth", "GLID_NON_EXISTENT_999", "Growth.bin", "成長リスト", "GLID_NON_EXISTENT_999")))
                self.assertEqual(app._mode.get(), "browse")

                # 3e. map_edit: stage unit & Dummy fallback
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("map_edit", "unit", "", "Dispos/SC00_01.bin", "配置", "Player", "", 0, dispos_name="SC00_01")))
                self.assertEqual(app._mode.get(), "map_edit")
                self.assertIsNotNone(app._map_editor._cur_stage)
                self.assertEqual(app._map_editor._cur_stage.dispos_name, "SC00_01")
                self.assertTrue(app.open_reference_target(mri.RefJumpTarget("map_edit", "unit", "", "Dispos/Dummy.bin", "配置", "", "", 0, dispos_name="Dummy")))
                self.assertEqual(app._mode.get(), "browse")

                # 3f. browse: Mod-effective file, Mod-only new file, and >2000-row jump
                if (mod_gd / "JobIntro.bin").is_file():
                    self.assertTrue(app.open_in_browser("JobIntro.bin", table_name="兵種グループ"))
                    self.assertTrue(app._current_bin_is_mod)
                    self.assertIn("[Mod生效版本]", app.detail_title.cget("text"))
                self.assertTrue(app.open_in_browser("CustomOnlyMod.bin"))
                self.assertTrue(app._current_bin_is_mod)
                if (van / "GameData" / "AssetTable.bin").is_file():
                    self.assertTrue(
                        app.open_in_browser("AssetTable.bin", table_name="アセットテーブル", row_idx=4500, field_name="条件")
                    )
                    self.assertEqual(app._selected_entry["row_idx"], 4500)
                    sel_f = app.field_tree.selection()
                    self.assertTrue(sel_f)
                    self.assertEqual(app.field_tree.item(sel_f[0], "text"), "条件")

                # --- Group 5: Inline Treeviews, 5 shortcut buttons & draft-guard cancel ---
                # 5a. Item inline ref Treeview + double-click jump + draft guard cancel
                app.open_reference_target(mri.RefJumpTarget("item_edit", "item", "IID_木製の剣"))
                app.update()
                self.assertGreater(len(app._item_editor.ref_panel._hit_by_iid), 5)
                # Double-click a SID_剣スキル forward hit in item inline ref Treeview -> jumps to skill_edit
                sk_hid = next(
                    (
                        hid for hid, h in app._item_editor.ref_panel._hit_by_iid.items()
                        if h.jump_target.mode == "skill_edit" and h.jump_target.entity_id == "SID_剣スキル"
                    ),
                    None,
                )
                self.assertIsNotNone(sk_hid)
                app._item_editor.ref_panel.tree.selection_set(sk_hid)
                app._item_editor.ref_panel._jump_selected()
                self.assertEqual(app._mode.get(), "skill_edit")
                self.assertEqual(
                    app._skill_editor.session.skill_table().rows[app._skill_editor._cur_skill_idx].key,
                    "SID_剣スキル",
                )
                app.open_reference_target(mri.RefJumpTarget("item_edit", "item", "IID_木製の剣"))
                btn_i = _find_first_button_with_text(app._item_editor, "查全局引用")
                self.assertIsNotNone(btn_i)
                btn_i.invoke()
                self.assertEqual(app._mode.get(), "ref_query")
                self.assertEqual(app._ref_query_frame._cur_entity_id, "IID_木製の剣")

                # Draft guard cancel on item editor must NOT jump or fall back to browse
                app._mode.set("item_edit")
                app._on_mode_change()
                app._item_editor.select_item_by_id("IID_木製の剣")
                app._item_editor._name_zh_var.set("临时未应用草稿名称")
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=None) as m_cancel, \
                     mock.patch("mod_viewer.messagebox.showerror", side_effect=_fail_unexpected_modal("showerror")):
                    ok = app.open_reference_target(mri.RefJumpTarget("item_edit", "item", "IID_鉄の剣"))
                    self.assertFalse(ok)
                    m_cancel.assert_called_once()
                self.assertEqual(app._item_editor._name_zh_var.get(), "临时未应用草稿名称")

                # 5b. Skill inline ref Treeview + double-click jump + shortcut button + draft guard cancel
                app._mode.set("skill_edit")
                app._on_mode_change()
                app._skill_editor.select_skill_by_id("SID_剣スキル")
                app._skill_editor.s_nb.select(2)
                app._skill_editor._on_skill_tab_changed()
                app.update()
                self.assertGreater(len(app._skill_editor.s_ref_panel._hit_by_iid), 0)
                sk_rev_hid = next(iter(app._skill_editor.s_ref_panel._hit_by_iid.keys()))
                want_mode = app._skill_editor.s_ref_panel._hit_by_iid[sk_rev_hid].jump_target.mode
                app._skill_editor.s_ref_panel.tree.selection_set(sk_rev_hid)
                app._skill_editor.s_ref_panel._jump_selected()
                self.assertEqual(app._mode.get(), want_mode)
                app._mode.set("skill_edit")
                app._on_mode_change()
                app._skill_editor.select_skill_by_id("SID_剣スキル")
                btn_s = _find_first_button_with_text(app._skill_editor, "查全局引用")
                self.assertIsNotNone(btn_s)
                btn_s.invoke()
                self.assertEqual(app._mode.get(), "ref_query")
                self.assertEqual(app._ref_query_frame._cur_entity_id, "SID_剣スキル")

                # 5c. Job shortcut button + refs_tree browse jump
                app._mode.set("job_edit")
                app._on_mode_change()
                app._job_editor.select_job_by_id("JID_闘士")
                btn_j = _find_first_button_with_text(app._job_editor, "查全局引用")
                self.assertIsNotNone(btn_j)
                btn_j.invoke()
                self.assertEqual(app._mode.get(), "ref_query")
                self.assertEqual(app._ref_query_frame._cur_entity_id, "JID_闘士")

                app._mode.set("job_edit")
                app._on_mode_change()
                app._job_editor._refs_cache = [{
                    "file": "Growth.bin",
                    "table": "自動成長兵種判定",
                    "key": "AGJID_闘士",
                    "field": "兵種",
                    "detail": "闘士",
                    "target_mode": "browse",
                }]
                app._job_editor.refs_tree.delete(*app._job_editor.refs_tree.get_children())
                app._job_editor.refs_tree.insert("", "end", iid="REF:0", text="Growth.bin")
                app._job_editor.refs_tree.selection_set("REF:0")
                app._job_editor._jump_selected_ref()
                self.assertEqual(app._mode.get(), "browse")
                self.assertEqual(app._current_file_rel, "Growth.bin")

                # 5d. Person shortcut button
                app._mode.set("person_edit")
                app._on_mode_change()
                app._person_editor.select_person_by_id("PID_カイ")
                btn_p = _find_first_button_with_text(app._person_editor, "查全局引用")
                self.assertIsNotNone(btn_p)
                btn_p.invoke()
                self.assertEqual(app._mode.get(), "ref_query")
                self.assertEqual(app._ref_query_frame._cur_entity_id, "PID_カイ")

                # 5e. Map shortcut button (both with no unit -> info modal, and with selected unit)
                app._mode.set("map_edit")
                app._on_mode_change()
                app._map_editor._cur_unit = None
                btn_m = _find_first_button_with_text(app._map_editor, "查全局引用")
                self.assertIsNotNone(btn_m)
                with mock.patch("map_config_ui.messagebox.showinfo") as m_info:
                    btn_m.invoke()
                    m_info.assert_called_once()
                app.open_reference_target(mri.RefJumpTarget("map_edit", "unit", "", "Dispos/SC00_01.bin", "配置", "Player", "", 0, dispos_name="SC00_01"))
                if app._map_editor._cur_unit is not None and app._map_editor._cur_unit[2].values.get("個人"):
                    want_pid = app._map_editor._cur_unit[2].values["個人"]
                    btn_m.invoke()
                    self.assertEqual(app._mode.get(), "ref_query")
                    self.assertEqual(app._ref_query_frame._cur_entity_id, want_pid)

                # --- Round 1 Codex Review Regressions (P1-01..P1-03, P2-02..P2-04) ---
                self._verify_round1_review_regressions(app, van, mod_gd)
            finally:
                app.destroy()

    def _wait_for_pending_ref_refresh(self, app: mv.ModViewerApp, prev_gen: int, timeout_s: float = 10.0) -> mri.GlobalRefSnapshot:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            app.update()
            snap = app.get_ref_index_manager().snapshot
            if (
                not app._ref_building
                and app._ref_debounce_after_id is None
                and not app._ref_dirty_pending
                and snap is not None
                and snap.generation > prev_gen
            ):
                app.update()
                return snap
            time.sleep(0.02)
        raise AssertionError(f"Timed out waiting for auto ref refresh after gen={prev_gen}")

    def _verify_round1_review_regressions(
        self,
        app: mv.ModViewerApp,
        van: Path,
        mod_gd: Path,
    ) -> None:
        # Prepare a terrain file for SC00_01 if available so chest editing works cleanly
        if (GAMEDATA / "Terrains").is_dir():
            t_dst = van / "GameData" / "Terrains"
            t_dst.mkdir(parents=True, exist_ok=True)
            bf_s = app._map_editor.session.find_stage_by_dispos("SC00_01") if hasattr(app._map_editor.session, "find_stage_by_dispos") else app._map_editor.find_stage_by_dispos("SC00_01")
            if bf_s is not None and bf_s.terrain_name:
                t_src = GAMEDATA / "Terrains" / f"{bf_s.terrain_name}.txt"
                if t_src.is_file():
                    shutil.copy2(t_src, t_dst / t_src.name)

        # ---- P2-03: Delayed Tk <<TreeviewSelect>> events do NOT reset jumps ----
        if (van / "GameData" / "AssetTable.bin").is_file():
            self.assertTrue(
                app.open_in_browser("AssetTable.bin", table_name="アセットテーブル", row_idx=4500, field_name="条件")
            )
            for _ in range(4):
                app.update()
            self.assertEqual(app.entry_tree.selection(), ("E:4500",))
            self.assertEqual(app._selected_entry["row_idx"], 4500)
            sel_f = app.field_tree.selection()
            self.assertTrue(sel_f)
            self.assertEqual(app.field_tree.item(sel_f[0], "text"), "条件")

        self.assertTrue(
            app.open_reference_target(
                mri.RefJumpTarget("map_edit", "unit", "", "Dispos/SC00_01.bin", "配置", "Player", "", 0, dispos_name="SC00_01")
            )
        )
        for _ in range(4):
            app.update()
        self.assertEqual(app._map_editor._cur_stage.dispos_name, "SC00_01")
        self.assertIsNotNone(app._map_editor._cur_unit)
        self.assertEqual((app._map_editor._cur_unit[0], app._map_editor._cur_unit[1]), ("Player", 0))
        self.assertEqual(app._map_editor.unit_tree.selection(), ("U:Player:0",))
        self.assertEqual(app._map_editor.map_canvas.selected_unit, ("Player", 0))

        # ---- P2-04: Browser cache detects external disk changes & missing row returns False ----
        mod_ji = mod_gd / "JobIntro.bin"
        if mod_ji.is_file():
            self.assertTrue(app.open_in_browser("JobIntro.bin", table_name="兵種グループ"))
            # Modify disk file with a distinct value and bump mtime
            ji_bf = gb.read_bin(mod_ji)
            ji_tbl = ji_bf.table("兵種グループ")
            first_grp = ji_tbl.groups[0].name if ji_tbl.kind == 2 else ""
            first_row = ji_tbl.groups[0].rows[0] if ji_tbl.kind == 2 else ji_tbl.rows[0]
            first_row.values["武器"] = "IID_鋼の剣"
            new_bytes = gb.write_bin(ji_bf)
            prev_mtime = mod_ji.stat().st_mtime_ns
            mod_ji.write_bytes(new_bytes)
            os.utime(mod_ji, ns=(prev_mtime + 2_000_000_000, prev_mtime + 2_000_000_000))
            self.assertTrue(
                app.open_in_browser(
                    "JobIntro.bin",
                    table_name="兵種グループ",
                    group_name=first_grp or None,
                    row_key=first_row.key or None,
                    row_idx=0,
                    field_name="武器",
                )
            )
            for _ in range(3):
                app.update()
            sel_f = app.field_tree.selection()
            self.assertTrue(sel_f)
            self.assertIn("IID_鋼の剣", str(app.field_tree.item(sel_f[0], "values")))
            # Missing specific row must return False (not silently select row 0)
            self.assertFalse(
                app.open_in_browser("JobIntro.bin", table_name="兵種グループ", row_key="NON_EXISTENT_KEY_999")
            )

        # ---- P1-01 & P1-02: Map chest draft (Cancel / Discard / Apply) + invalid unit/chest/multi-draft ----
        app._mode.set("map_edit")
        app._on_mode_change()
        med = app._map_editor
        med.select_stage_unit("SC00_01", "Player", 0)
        app.update()
        st = med._cur_stage
        # Invalid unit level 999 + Yes -> blocks jump and preserves "999"
        orig_lv = med.u_vars["lv"].get()
        med.u_vars["lv"].set("999")
        with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=True) as m_ask, \
             mock.patch("map_config_ui.messagebox.showerror") as m_err:
            ok = med.select_stage_unit("SC00_01", "Enemy", 0)
            self.assertFalse(ok)
            m_ask.assert_called_once()
            m_err.assert_called_once()
        self.assertEqual(med.u_vars["lv"].get(), "999")
        med.u_vars["lv"].set(orig_lv)

        # Multi-draft: valid stage level + invalid unit level -> blocks jump
        orig_st_rel = med.st_rel_lv.get()
        med.st_rel_lv.set("1")
        med.u_vars["lv"].set("999")
        with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=True), \
             mock.patch("map_config_ui.messagebox.showerror") as m_err:
            self.assertFalse(med.select_stage_unit("SC00_01", "Enemy", 0))
            m_err.assert_called_once()
        self.assertEqual(med.u_vars["lv"].get(), "999")
        med.st_rel_lv.set(orig_st_rel)
        med.u_vars["lv"].set(orig_lv)

        # Chest draft tests (if terrain loaded for SC00_01)
        if med.session.stage_terrain_grid(st) is not None:
            med.session.add_chest(st, 1, 1, "TID_宝箱_下")
            med._refresh_stage_chests()
            first_sub = next(cid for cid, r in med._chest_rows.items() if r.get("editable"))
            med.chest_tree.selection_set(first_sub)
            med._on_chest_select()
            # 1) Invalid chest coord + Yes -> blocks jump
            med.c_x.set("999")
            with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=True), \
                 mock.patch("map_config_ui.messagebox.showerror") as m_err:
                self.assertFalse(med.select_stage_unit("SC00_01", "Enemy", 0))
                m_err.assert_called_once()
            self.assertEqual(med.c_x.get(), "999")
            # 2) Valid chest edit + Cancel -> stays with draft
            med.c_x.set("2")
            with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=None):
                self.assertFalse(med.select_stage_unit("SC00_01", "Enemy", 0))
            self.assertEqual(med.c_x.get(), "2")
            # 3) Valid chest edit + Discard (No) -> jumps to Enemy[0] without updating session
            with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=False):
                self.assertTrue(med.select_stage_unit("SC00_01", "Enemy", 0))
            self.assertEqual(med._cur_unit[:2], ("Enemy", 0))
            sub_after_no, _ = med.session.stage_chests(st)
            self.assertEqual(sub_after_no[0]["x"], 1)
            # 4) Valid chest edit + Apply (Yes) -> applies chest update to session and jumps to Player[0]
            med._refresh_stage_chests()
            first_sub = next(cid for cid, r in med._chest_rows.items() if r.get("editable"))
            med.chest_tree.selection_set(first_sub)
            med._on_chest_select()
            med.c_x.set("2")
            with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=True) as m_ask:
                self.assertTrue(med.select_stage_unit("SC00_01", "Player", 0))
                m_ask.assert_called_once()
            self.assertEqual(med._cur_unit[:2], ("Player", 0))
            sub_after_yes, _ = med.session.stage_chests(st)
            self.assertEqual(sub_after_yes[0]["x"], 2)

        # ---- P1-02 & P1-03: Item shop/lottery/val invalid draft blocks jump & same-target preserves draft ----
        app._mode.set("item_edit")
        app._on_mode_change()
        ied = app._item_editor
        shop_grp = ied.session.shops_table().groups[0].name
        self.assertTrue(ied.select_shop_row(shop_grp, 0))
        ied.s_vars["値段"].set("abc")
        # Same target jump -> no dialog, preserves draft
        with mock.patch("item_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("askyesnocancel")):
            self.assertTrue(ied.select_shop_row(shop_grp, 0))
        self.assertEqual(ied.s_vars["値段"].get(), "abc")
        # Different target + Yes on invalid price -> blocks jump, preserves draft
        import mod_ref_ui as _guard_ui
        _seen_previews: list[str] = []
        def _confirm_item_preview(dlg):
            self.assertIsInstance(dlg, _guard_ui.ImpactPreviewDialog)
            self.assertEqual(dlg.report.target, "IID_木製の剣")
            self.assertTrue(dlg.report.is_shared_mutation)
            self.assertFalse(dlg.report.can_mute)
            dlg.confirm.invoke()
            _seen_previews.append(dlg.report.target)
            return dlg.result
        with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=True), \
             mock.patch("item_config_ui.messagebox.showerror") as m_err, \
             mock.patch.object(_guard_ui._GuardDialog, "show", _confirm_item_preview):
            self.assertFalse(ied.select_shop_row(shop_grp, 1))
            m_err.assert_called_once()
        self.assertEqual(_seen_previews, ["IID_木製の剣"])
        self.assertEqual(ied.s_vars["値段"].get(), "abc")
        # Discard draft cleanly
        with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
            self.assertTrue(ied.select_shop_row(shop_grp, 1))

        # ---- P1-02 & P1-03: Skill blessing same-target preserves draft & invalid blocks jump ----
        app._mode.set("skill_edit")
        app._on_mode_change()
        sed = app._skill_editor
        bl1 = sed.session.skill_blessing_table().rows[1].key
        bl2 = sed.session.skill_blessing_table().rows[2].key
        self.assertTrue(sed.select_blessing_by_id(bl1))
        sed.b_vars["ノーマル"].set("abc")
        with mock.patch("skill_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("askyesnocancel")):
            self.assertTrue(sed.select_blessing_by_id(bl1))
        self.assertEqual(sed.b_vars["ノーマル"].get(), "abc")
        with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=True), \
             mock.patch("skill_config_ui.messagebox.showerror") as m_err:
            self.assertFalse(sed.select_blessing_by_id(bl2))
            m_err.assert_called_once()
        self.assertEqual(sed.b_vars["ノーマル"].get(), "abc")
        with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=False):
            self.assertTrue(sed.select_blessing_by_id(bl2))

        # ---- P1-03: Job ride & support same-target jump preserves draft ----
        app._mode.set("job_edit")
        app._on_mode_change()
        jed = app._job_editor
        ride_key = jed.session.all_ride_ids()[0]
        self.assertTrue(jed.select_ride_by_id(ride_key))
        jed._ride_stat_vars["HP"].set("99")
        jed._ride_dirty = True
        with mock.patch("job_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("askyesnocancel")):
            self.assertTrue(jed.select_ride_by_id(ride_key))
        self.assertTrue(jed._ride_dirty)
        self.assertEqual(jed._ride_stat_vars["HP"].get(), "99")
        jed._ride_dirty = False

        sup_grp = jed.session.support_group_names()[0]
        self.assertTrue(jed.select_support_group(sup_grp))
        jed._support_dirty = True
        jed._sup_cell_vars[0]["物攻"].set("77")
        with mock.patch("job_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("askyesnocancel")):
            self.assertTrue(jed.select_support_group(sup_grp))
        self.assertTrue(jed._support_dirty)
        self.assertEqual(jed._sup_cell_vars[0]["物攻"].get(), "77")
        jed._support_dirty = False

        # ---- P2-02: Auto incremental refresh while floating window is open ----
        app.open_global_ref_query("IID_鉄の剣", popout=True)
        app._ref_window.withdraw()
        app.update()
        # Mutate in map_edit: replace a unit's weapon with IID_木製の剣 -> floating window auto-updates
        app._mode.set("map_edit")
        app._on_mode_change()
        med.select_stage_unit("SC00_01", "Player", 0)
        app.update()
        gen_before = app.get_ref_index_manager().snapshot.generation
        med.item_vars[0][0].set("IID_木製の剣")
        self.assertTrue(med._apply_unit_edit())
        snap_after_map = self._wait_for_pending_ref_refresh(app, gen_before)
        self.assertIs(app._ref_window.browser._snapshot, snap_after_map)
        w_res = snap_after_map.query_entity("IID_木製の剣")
        self.assertTrue(
            any(h.file_rel == "Dispos/SC00_01.bin" and h.source_layer == "memory" for h in w_res.reverse)
        )

        # Mutate during active build -> _ref_dirty_pending queues follow-up refresh
        app._ref_building = True
        app._ref_dirty_pending = False
        app.notify_editor_data_changed()
        self.assertTrue(app._ref_dirty_pending)
        app._ref_building = False
        app._ref_dirty_pending = False

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r2_p2_01_dual_session_person_bin_overlay_and_conflict_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            ms = mc.MapConfigSession(van)
            ps = pc.PersonConfigSession(van)

            # Non-conflicting edits on different fields of PID_カイ
            m_prow = ms.person_row("PID_カイ")
            p_prow = ps.cur_bins["person"].table("個人").rows[
                next(i for i, r in enumerate(ps.cur_bins["person"].table("個人").rows) if r.key == "PID_カイ")
            ]
            self.assertIsNotNone(m_prow)
            orig_m_drop = list(m_prow.values.get("落下アイテム", []) or [])
            orig_p_rel = int(p_prow.values.get("相対成長", 0) or 0)
            m_prow.values["落下アイテム"] = ["IID_木製の剣"]
            ms.mark_bin_dirty("Person.bin")
            p_prow.values["相対成長"] = orig_p_rel + 1
            ps.dirty_bins["person"] = True
            ps._edit_seq += 1

            sessions = mri.LoadedSessionsSnapshot(person_session=ps, map_session=ms)
            mgr = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions)
            snap = mgr.build(force_full=True)
            wood_hits = snap.query_entity("IID_木製の剣").reverse
            self.assertTrue(
                any(
                    h.file_rel == "Person.bin"
                    and h.row_key == "PID_カイ"
                    and h.field == "落下アイテム"
                    and h.source_layer == "memory"
                    for h in wood_hits
                ),
                "Map-side Person.bin ref must survive when Person session is also dirty on another field",
            )
            self.assertEqual(snap.diagnostics, ())

            # Conflicting edits on the SAME field (落下アイテム) -> keep BOTH refs + emit diagnostic
            p_prow.values["落下アイテム"] = ["IID_鉄の剣"]
            ps._edit_seq += 1
            snap2 = mgr.refresh()
            self.assertTrue(
                any(
                    h.file_rel == "Person.bin"
                    and h.row_key == "PID_カイ"
                    and h.field == "落下アイテム"
                    for h in snap2.query_entity("IID_木製の剣").reverse
                )
            )
            self.assertTrue(
                any(
                    h.file_rel == "Person.bin"
                    and h.row_key == "PID_カイ"
                    and h.field == "落下アイテム"
                    for h in snap2.query_entity("IID_鉄の剣").reverse
                )
            )
            self.assertTrue(
                any("PID_カイ" in d and "落下アイテム" in d and "冲突" in d for d in snap2.diagnostics),
                f"Expected conflict diagnostic, got: {snap2.diagnostics}",
            )
            # Zero mutation of source sessions or dirty flags
            self.assertEqual(m_prow.values["落下アイテム"], ["IID_木製の剣"])
            self.assertEqual(p_prow.values["落下アイテム"], ["IID_鉄の剣"])
            self.assertIn("Person.bin", ms._dirty_bins)
            self.assertTrue(ps.dirty_bins["person"])
            self.assertNotEqual(orig_m_drop, ["__impossible__"])

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r2_p2_03_multi_dirty_per_file_incremental_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)

            # (a) MapConfigSession: 3 dirty files -> edit only Dispos/SC00_01.bin
            ms = mc.MapConfigSession(van)
            ms.apply_preset(["SC00_01"], level_delta=1, stat_add=1, drop_mode="all")
            self.assertGreaterEqual(len(ms._dirty_bins), 2)
            sessions_m = mri.LoadedSessionsSnapshot(map_session=ms)
            mgr_m = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions_m)
            mgr_m.build(force_full=True)
            before_m = mgr_m.file_parse_count
            st = next(s for s in ms.stages() if s.dispos_name == "SC00_01")
            grp = ms.dispos_groups(st)[0]
            grp.rows[0].values["配置X"] = int(grp.rows[0].values.get("配置X", 0)) + 1
            ms.mark_bin_dirty("Dispos/SC00_01.bin")
            snap_m = mgr_m.refresh()
            self.assertEqual(snap_m.stats.last_refresh_files, ("Dispos/SC00_01.bin",))
            self.assertEqual(mgr_m.file_parse_count - before_m, 1)

            # (b) ItemConfigSession (shared Item + Skill): both dirty -> edit only Skill.bin
            iss = ic.ItemConfigSession(van, None)
            item_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_木製の剣")
            iss.update_item_row(item_idx, {"重さ": int(iss.items_table().rows[item_idx].values.get("重さ", 0)) + 1})
            sk_tbl = iss.cur_skill_bf.table("スキル")
            sk_row = sk_tbl.rows[1]
            sk_field = "威力" if "威力" in sk_row.values else next(k for k, v in sk_row.values.items() if isinstance(v, int))
            sk_row.values[sk_field] = int(sk_row.values.get(sk_field, 0) or 0) + 1
            iss._skill_dirty = True
            iss._session_rev += 1
            sessions_i = mri.LoadedSessionsSnapshot(item_skill_session=iss)
            mgr_i = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions_i)
            mgr_i.build(force_full=True)
            before_i = mgr_i.file_parse_count
            sk_row.values[sk_field] = int(sk_row.values.get(sk_field, 0) or 0) + 1
            iss._skill_dirty = True
            iss._session_rev += 1
            snap_i = mgr_i.refresh()
            self.assertEqual(snap_i.stats.last_refresh_files, ("Skill.bin",))
            self.assertEqual(mgr_i.file_parse_count - before_i, 1)

            # (c) PersonConfigSession: Person.bin + Growth.bin both dirty -> edit only Growth.bin
            ps = pc.PersonConfigSession(van)
            p_row = ps.cur_bins["person"].table("個人").rows[0]
            p_row.values["相対成長"] = int(p_row.values.get("相対成長", 0) or 0) + 1
            ps.dirty_bins["person"] = True
            g_tbl = ps.cur_bins["growth"].table("成長リスト")
            g_row = g_tbl.rows[0] if g_tbl.kind == 1 else g_tbl.groups[0].rows[0]
            g_field = "カテゴリ" if "カテゴリ" in g_row.values else next(k for k, v in g_row.values.items() if isinstance(v, int))
            g_row.values[g_field] = int(g_row.values.get(g_field, 0) or 0)
            ps.dirty_bins["growth"] = True
            ps._edit_seq += 1
            sessions_p = mri.LoadedSessionsSnapshot(person_session=ps)
            mgr_p = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions_p)
            mgr_p.build(force_full=True)
            before_p = mgr_p.file_parse_count
            # Mutate a real field in Growth.bin
            if "クラス" in g_row.values:
                g_row.values["クラス"] = "JID_闘士"
            else:
                g_row.values[g_field] = int(g_row.values.get(g_field, 0) or 0) + 1
            ps._edit_seq += 1
            snap_p = mgr_p.refresh()
            self.assertEqual(snap_p.stats.last_refresh_files, ("Growth.bin",))
            self.assertEqual(mgr_p.file_parse_count - before_p, 1)

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r2_p1_01_map_batch_preset_refreshes_unit_form_and_guards_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            mod_dir = Path(tmp) / "mod"
            (mod_dir / "GameData").mkdir(parents=True, exist_ok=True)
            with mock.patch("mod_viewer.save_ui_settings"), \
                 mock.patch("mod_viewer.messagebox.showerror", side_effect=_fail_unexpected_modal("showerror")), \
                 mock.patch("map_config_ui.messagebox.showerror", side_effect=_fail_unexpected_modal("map.showerror")), \
                 mock.patch("map_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("map.askyesnocancel")):
                app = mv.ModViewerApp(vanilla_dir=van, mod_dir=mod_dir, initial_mode="map_edit")
                app.withdraw()
                try:
                    med = app._map_editor
                    self.assertTrue(med.select_stage_unit("SC00_01", "Enemy", 0))
                    app.update()
                    _g, _idx, row = med._cur_unit
                    ik0, dk0 = mc.ITEM_SLOTS[0]
                    row.values[dk0] = 0
                    # Ensure Enemy[0] holds an item in slot 1 so drop_mode="all" flips it to 1
                    if not row.values.get(ik0):
                        row.values[ik0] = "IID_青銅の斧_チュートリアル"
                    med._on_unit_select(force=True)
                    self.assertFalse(med.item_vars[0][2].get())

                    # Unapplied draft + batch preset + Cancel -> aborts batch & preserves draft
                    orig_lv = med.u_vars["lv"].get()
                    med.u_vars["lv"].set("77")
                    with mock.patch("map_config_ui.messagebox.askyesnocancel", return_value=None) as m_ask:
                        med._run_batch()
                        m_ask.assert_called_once()
                    self.assertEqual(med.u_vars["lv"].get(), "77")
                    self.assertEqual(int(row.values.get(dk0, 0)), 0)
                    med.u_vars["lv"].set(orig_lv)

                    # Run batch preset with drop_mode="all" on current stage
                    med.b_scope.set("current")
                    med.b_lv.set("0")
                    med.b_add.set("0")
                    med.b_scale.set("1.0")
                    med.b_drop_mode.set("all")
                    med.b_add_drop.set("")
                    with mock.patch("map_config_ui.messagebox.showinfo") as m_info:
                        med._run_batch()
                        m_info.assert_called_once()
                    self.assertEqual(int(row.values.get(dk0, 0)), 1)
                    self.assertTrue(med.item_vars[0][2].get(), "Unit form drop checkbox must refresh after batch preset")

                    # Edit only coordinate X and apply -> drop flag must remain 1 (not overwritten back to 0)
                    cur_x = int(med.u_vars["x"].get())
                    med.u_vars["x"].set(str(cur_x + 1))
                    self.assertTrue(med._apply_unit_edit())
                    self.assertEqual(int(row.values.get(dk0, 0)), 1)
                    self.assertEqual(int(row.values.get("配置X", 0)), cur_x + 1)
                finally:
                    app.destroy()

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r2_p2_02_root_switch_discards_queued_stale_snapshot_and_refreshes_inline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            mod1 = Path(tmp) / "mod1"
            mod2 = Path(tmp) / "mod2"
            (mod1 / "GameData").mkdir(parents=True, exist_ok=True)
            (mod2 / "GameData").mkdir(parents=True, exist_ok=True)
            with mock.patch("mod_viewer.save_ui_settings"), \
                 mock.patch("mod_viewer.messagebox.showerror", side_effect=_fail_unexpected_modal("showerror")), \
                 mock.patch("mod_viewer.messagebox.askyesnocancel", return_value=False):
                app = mv.ModViewerApp(vanilla_dir=van, mod_dir=mod1, initial_mode="item_edit")
                app.withdraw()
                try:
                    # Ensure initial index snapshot exists for mod1
                    mgr = app.get_ref_index_manager()
                    old_snap = mgr.build(force_full=True)
                    old_gen = mgr.build_generation
                    app._ref_active_gen = old_gen

                    seen_gens: list[int] = []
                    app._ref_listeners.append(lambda s: seen_gens.append(s.generation))

                    # Queue a stale completed snapshot BEFORE switching mod dir
                    app._ref_worker_queue.put(("done", (old_gen, old_snap, None)))

                    # Switch Mod dir while in item_edit (neither ref_query nor floating window open)
                    with mock.patch.object(app, "request_ref_index_build", wraps=app.request_ref_index_build) as m_req:
                        self.assertTrue(app.set_mod_dir(mod2))
                        m_req.assert_called_once()
                    # Poll queue after root switch -> stale snapshot MUST be discarded
                    app._poll_ref_worker()
                    self.assertNotIn(old_gen, seen_gens, "Stale queued snapshot from previous Mod dir must NOT be broadcast")
                    self.assertGreater(mgr.build_generation, old_gen)
                    # Let new build finish cleanly
                    self._wait_for_pending_ref_refresh(app, old_gen)
                finally:
                    app.destroy()

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r2_p3_01_left_pane_filter_and_count_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            mgr = mri.GlobalRefIndexManager(van, None)
            snap = mgr.build(force_full=True)
            root = tk.Tk()
            root.withdraw()
            try:
                from mod_ui_theme import THEMES
                frame = mru.GlobalRefBrowserFrame(root, dict(THEMES["light"]))
                frame.apply_snapshot(snap)
                frame.focus_entity("IID_木製の剣")
                self.assertTrue(frame.entity_tree.exists("IID_木製の剣"))

                # Switch type filter to PID -> IID_木製の剣 must NOT be pinned into PID list
                frame._type_cb.current(3)  # PID
                frame._on_type_combo()
                self.assertFalse(frame.entity_tree.exists("IID_木製の剣"))
                shown = len(frame.entity_tree.get_children())
                self.assertGreater(shown, 0)
                self.assertIn(f"{shown}", frame._entity_count_lbl.cget("text"))

                # Search non-existent keyword -> 0 rows and "0 项"
                frame._entity_query.set("ZZZZ_NON_EXISTENT_999")
                frame._refresh_entity_list()
                self.assertEqual(frame.entity_tree.get_children(), ())
                self.assertEqual(frame._entity_count_lbl.cget("text"), "0 项")
            finally:
                root.destroy()

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r3_p2_01_dual_session_conflict_list_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            ms = mc.MapConfigSession(van)
            ps = pc.PersonConfigSession(van)
            m_prow = ms.person_row("PID_カイ")
            p_prow = next(r for r in ps.cur_bins["person"].table("個人").rows if r.key == "PID_カイ")
            sessions = mri.LoadedSessionsSnapshot(person_session=ps, map_session=ms)
            mgr = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions)

            def _drop_hits(snap: mri.GlobalRefSnapshot):
                fwd = [
                    h for h in snap.query_entity("PID_カイ").forward
                    if h.file_rel == "Person.bin" and h.row_key == "PID_カイ" and h.field == "落下アイテム"
                ]
                return fwd

            def _rev_drop_hits(snap: mri.GlobalRefSnapshot, iid: str):
                return [
                    h for h in snap.query_entity(iid).reverse
                    if h.file_rel == "Person.bin" and h.row_key == "PID_カイ" and h.field == "落下アイテム"
                ]

            # (a) Partially overlapping lists: [wood, iron] vs [wood, steel]
            p_prow.values["落下アイテム"] = ["IID_木製の剣", "IID_鉄の剣"]
            ps.dirty_bins["person"] = True
            ps._edit_seq += 1
            m_prow.values["落下アイテム"] = ["IID_木製の剣", "IID_鋼の剣"]
            ms.mark_bin_dirty("Person.bin")
            snap1 = mgr.build(force_full=True)
            self.assertEqual(len(_rev_drop_hits(snap1, "IID_木製の剣")), 1)
            self.assertEqual(len(_rev_drop_hits(snap1, "IID_鉄の剣")), 1)
            self.assertEqual(len(_rev_drop_hits(snap1, "IID_鋼の剣")), 1)
            fwd1 = _drop_hits(snap1)
            self.assertEqual(len(fwd1), 3)
            self.assertEqual(len([h for h in fwd1 if "IID_木製の剣" in h.label]), 1)
            self.assertEqual(len(snap1.diagnostics), 1)
            self.assertIn("IID_鉄の剣", snap1.diagnostics[0])
            self.assertIn("IID_鋼の剣", snap1.diagnostics[0])

            # (b) Same items in different order: [wood, iron] vs [iron, wood]
            p_prow.values["落下アイテム"] = ["IID_木製の剣", "IID_鉄の剣"]
            ps._edit_seq += 1
            m_prow.values["落下アイテム"] = ["IID_鉄の剣", "IID_木製の剣"]
            ms.mark_bin_dirty("Person.bin")
            snap2 = mgr.refresh()
            self.assertEqual(len(_rev_drop_hits(snap2, "IID_木製の剣")), 1)
            self.assertEqual(len(_rev_drop_hits(snap2, "IID_鉄の剣")), 1)
            self.assertEqual(len(_drop_hits(snap2)), 2)

            # (c) Completely disjoint lists: [iron] vs [steel]
            p_prow.values["落下アイテム"] = ["IID_鉄の剣"]
            ps._edit_seq += 1
            m_prow.values["落下アイテム"] = ["IID_鋼の剣"]
            ms.mark_bin_dirty("Person.bin")
            snap3 = mgr.refresh()
            self.assertEqual(len(_rev_drop_hits(snap3, "IID_鉄の剣")), 1)
            self.assertEqual(len(_rev_drop_hits(snap3, "IID_鋼の剣")), 1)
            self.assertEqual(len(_drop_hits(snap3)), 2)

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r3_p3_01_dirty_count_transition_keeps_stable_sig(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)

            # (a) PersonConfigSession: 1-dirty -> 2-dirty -> consecutive -> back to 1-dirty
            ps = pc.PersonConfigSession(van)
            p_row = ps.cur_bins["person"].table("個人").rows[0]
            p_row.values["相対成長"] = int(p_row.values.get("相対成長", 0) or 0) + 1
            ps.dirty_bins["person"] = True
            ps._edit_seq += 1
            sessions_p = mri.LoadedSessionsSnapshot(person_session=ps)
            mgr_p = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions_p)
            mgr_p.build(force_full=True)

            # Transition 1-dirty -> 2-dirty (only Growth.bin modified)
            before1 = mgr_p.file_parse_count
            g_tbl = ps.cur_bins["growth"].table("成長リスト")
            g_row = g_tbl.rows[0] if g_tbl.kind == 1 else g_tbl.groups[0].rows[0]
            g_field = "カテゴリ" if "カテゴリ" in g_row.values else next(k for k, v in g_row.values.items() if isinstance(v, int))
            orig_g_val = int(g_row.values.get(g_field, 0) or 0)
            g_row.values[g_field] = orig_g_val + 1
            ps.dirty_bins["growth"] = True
            ps._edit_seq += 1
            snap_1to2 = mgr_p.refresh()
            self.assertEqual(snap_1to2.stats.last_refresh_files, ("Growth.bin",))
            self.assertEqual(mgr_p.file_parse_count - before1, 1)

            # Consecutive edit on Growth.bin only
            before2 = mgr_p.file_parse_count
            g_row.values[g_field] = orig_g_val + 2
            ps._edit_seq += 1
            snap_2nd = mgr_p.refresh()
            self.assertEqual(snap_2nd.stats.last_refresh_files, ("Growth.bin",))
            self.assertEqual(mgr_p.file_parse_count - before2, 1)

            # Transition 2-dirty -> 1-dirty (Growth.bin reverted clean, Person.bin untouched)
            g_row.values[g_field] = orig_g_val
            ps.dirty_bins["growth"] = False
            ps._edit_seq += 1
            snap_2to1 = mgr_p.refresh()
            self.assertNotIn("Person.bin", snap_2to1.stats.last_refresh_files)

            # (b) JobConfigSession: 1-dirty (Job.bin) -> 2-dirty (add Job.msbt.zst)
            js = jc.JobConfigSession(van, None)
            j_row = js.cur_job.table("兵種").rows[0]
            j_int_field = next(k for k, v in j_row.values.items() if isinstance(v, int))
            j_row.values[j_int_field] = int(j_row.values.get(j_int_field, 0) or 0) + 1
            js.dirty_bin = True
            js._edit_seq += 1
            sessions_j = mri.LoadedSessionsSnapshot(job_session=js)
            mgr_j = mri.GlobalRefIndexManager(van, None, session_provider=lambda: sessions_j)
            mgr_j.build(force_full=True)
            before_j = mgr_j.file_parse_count
            js.set_job_text("JID_兵士", "名前", "测试稳定签名兵种")
            snap_j = mgr_j.refresh()
            self.assertNotIn("Job.bin", snap_j.stats.last_refresh_files)
            self.assertEqual(mgr_j.file_parse_count - before_j, 0)

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r3_p2_02_map_same_unit_hidden_by_filter_and_missing_unit_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            van = Path(tmp) / "van"
            _make_mini_vanilla(van)
            mod_dir = Path(tmp) / "mod"
            (mod_dir / "GameData").mkdir(parents=True, exist_ok=True)
            with mock.patch("mod_viewer.save_ui_settings"), \
                 mock.patch("mod_viewer.messagebox.showerror", side_effect=_fail_unexpected_modal("showerror")), \
                 mock.patch("map_config_ui.messagebox.showerror", side_effect=_fail_unexpected_modal("map.showerror")), \
                 mock.patch("map_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected_modal("map.askyesnocancel")):
                app = mv.ModViewerApp(vanilla_dir=van, mod_dir=mod_dir, initial_mode="map_edit")
                app.withdraw()
                try:
                    med = app._map_editor
                    self.assertTrue(med.select_stage_unit("SC00_01", "Player", 0))
                    app.update()
                    # Hide current Player[0] behind "only enemies" filter while keeping an unapplied draft
                    orig_lv = med.u_vars["lv"].get()
                    med.u_vars["lv"].set("88")
                    med.only_enemies.set(True)
                    med._refresh_stage_units()
                    self.assertFalse(med.unit_tree.exists("U:Player:0"))
                    self.assertTrue(med.map_canvas.only_enemies)
                    # Jumping to the same hidden Player[0] must clear filter, restore selection, and keep draft
                    self.assertTrue(med.select_stage_unit("SC00_01", "Player", 0))
                    for _ in range(4):
                        app.update()
                    self.assertFalse(med.only_enemies.get())
                    self.assertEqual(med.unit_tree.selection(), ("U:Player:0",))
                    self.assertFalse(med.map_canvas.only_enemies)
                    self.assertEqual(med.map_canvas.selected_unit, ("Player", 0))
                    self.assertEqual(med.u_vars["lv"].get(), "88")
                    # Explicit non-existent unit row must return False (not silently succeed)
                    med.u_vars["lv"].set(orig_lv)
                    self.assertFalse(med.select_stage_unit("SC00_01", "Enemy", 9999))
                finally:
                    app.destroy()

    @unittest.skipUnless(_has_local_gamedata(), "local GameData/ not present")
    def test_r3_p3_02_incremental_refresh_preserves_pinned_entity_beyond_600(self) -> None:
        mgr = mri.GlobalRefIndexManager(HERE, None)
        snap = mgr.build(force_full=True)
        root = tk.Tk()
        root.withdraw()
        try:
            from mod_ui_theme import THEMES
            frame = mru.GlobalRefBrowserFrame(root, dict(THEMES["dark"]))
            frame.apply_snapshot(snap)
            # PID_カイ sorts past index 600 under ALL filter
            frame.focus_entity("PID_カイ")
            self.assertTrue(frame.entity_tree.exists("PID_カイ"))
            self.assertEqual(frame.entity_tree.selection(), ("PID_カイ",))
            # Simulate incremental refresh -> pinned PID_カイ must stay visible & selected
            frame.apply_snapshot(snap)
            self.assertTrue(frame.entity_tree.exists("PID_カイ"))
            self.assertEqual(frame.entity_tree.selection(), ("PID_カイ",))
            # Switch active filter to IID -> subsequent apply_snapshot must NOT inject PID_カイ back
            frame._type_cb.current(1)  # IID
            frame._on_type_combo()
            self.assertFalse(frame.entity_tree.exists("PID_カイ"))
            frame.apply_snapshot(snap)
            self.assertFalse(frame.entity_tree.exists("PID_カイ"))
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
