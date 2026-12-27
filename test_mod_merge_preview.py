"""test_mod_merge_preview.py - Phase 3J final diff preview acceptance tests (6 groups + real Tk GUI)."""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import gamedata_bin as gb
import mod_merge as mm
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_preflight as mmpf
import mod_merge_preview as mmpv
import mod_session_base as msb
import msbt
import person_config as pc

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bytes(root: Path, rel: str, data: bytes) -> Path:
    p = root / "romfs" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _write_bin(root: Path, rel_under_gd: str, bf: gb.BinFile) -> Path:
    p = root / "romfs" / "GameData" / rel_under_gd
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gb.write_bin(bf))
    return p


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): (len(data), _sha256_bytes(data))
        for p in sorted(root.rglob("*"))
        if p.is_file()
        for data in (p.read_bytes(),)
    }


def _has_real_bins() -> bool:
    return (
        (VAN_GD / "Item.bin").is_file()
        and (VAN_GD / "Person.bin").is_file()
        and (VAN_GD / "Reliance.bin").is_file()
        and (VAN_GD / "Dispos" / "SC13_11.bin").is_file()
    )


def _make_mini_vanilla_gd(dst_root: Path, rels: tuple[str, ...]) -> Path:
    for rel in rels:
        src = VAN_GD / rel
        dst = dst_root / "romfs" / "GameData" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return dst_root


def _make_section1_fixture(tmp_dir: Path) -> tuple[Path, Path, Path, str, str]:
    van = tmp_dir / "vanilla"
    ma = tmp_dir / "A"
    mb = tmp_dir / "B"
    for r in (van, ma, mb):
        (r / "romfs").mkdir(parents=True, exist_ok=True)
    _write_bytes(van, "GameData/Dummy.bin", b"\x00" * 16)
    _write_bytes(van, "UI/Other/theme.dat", b"orig")
    _write_bytes(ma, "UI/Other/theme.dat", b"modA")
    _write_bytes(mb, "UI/Other/theme.dat", b"modB")
    _write_bytes(ma, "UI/Face/clash.png", b"IMG_A")
    _write_bytes(mb, "UI/Face/clash.png", b"IMG_B")
    _write_bytes(mb, "UI/note.txt", b"note")
    _write_bytes(ma, "UI/empty.dat", b"")
    _write_bytes(van, "UI/same.dat", b"same")
    _write_bytes(ma, "UI/same.dat", b"same")
    cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
    cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")
    return van, ma, mb, cid_theme, cid_clash


def _assert_preview_matches_disk(
    test: unittest.TestCase,
    preview: mmpv.FinalDiffPreviewSnapshot,
    out_dir: Path,
) -> None:
    romfs = out_dir / "romfs"
    disk = _snapshot_tree(romfs)
    written_entries = [e for e in preview.files if e.written]
    test.assertEqual(len(written_entries), preview.written_count)
    test.assertEqual(tuple(e.rel_path for e in written_entries), preview.written_rel_paths)
    test.assertEqual(sorted(disk.keys()), list(preview.written_rel_paths))
    total_disk = 0
    for ent in written_entries:
        sz, sha = disk[ent.rel_path]
        total_disk += sz
        test.assertEqual(ent.output_size, sz, msg=ent.rel_path)
        test.assertEqual(ent.output_sha256, sha, msg=ent.rel_path)
        test.assertEqual(len(ent.output_sha256), 64, msg=ent.rel_path)
    test.assertEqual(preview.total_written_bytes, total_disk)
    for ent in preview.files:
        if not ent.written:
            test.assertNotIn(ent.rel_path, disk, msg=f"non-written file on disk: {ent.rel_path}")
            test.assertIsNone(ent.output_size)
            test.assertEqual(ent.output_sha256, "")


def _assert_immutable_no_payload(
    obj: object,
    *,
    _seen: set[int] | None = None,
    path: str = "$",
    forbid_mutable_containers: bool = False,
) -> None:
    if _seen is None:
        _seen = set()
    oid = id(obj)
    if oid in _seen:
        return
    if isinstance(obj, (bytes, bytearray, memoryview, gb.BinFile, Path, mm.MergePlan, mm.FilePlan, mm.MergeItem)):
        raise AssertionError(f"Leaked heavy/live object {type(obj).__name__} at {path}")
    if forbid_mutable_containers and isinstance(obj, (dict, list, set)):
        raise AssertionError(f"Leaked mutable container {type(obj).__name__} at {path}")
    if isinstance(obj, (str, int, float, bool, type(None))):
        return
    _seen.add(oid)
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_immutable_no_payload(k, _seen=_seen, path=f"{path}.<k>", forbid_mutable_containers=forbid_mutable_containers)
            _assert_immutable_no_payload(v, _seen=_seen, path=f"{path}[{k!r}]", forbid_mutable_containers=forbid_mutable_containers)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for i, v in enumerate(obj):
            _assert_immutable_no_payload(v, _seen=_seen, path=f"{path}[{i}]", forbid_mutable_containers=forbid_mutable_containers)
    elif hasattr(obj, "__dataclass_fields__"):
        for fn in obj.__dataclass_fields__:
            _assert_immutable_no_payload(
                getattr(obj, fn),
                _seen=_seen,
                path=f"{path}.{fn}",
                forbid_mutable_containers=forbid_mutable_containers,
            )


def _snapshot_plan_signature(plan: mm.MergePlan) -> str:
    return json.dumps(
        {
            "files": sorted(plan.files.keys()),
            "unchanged": list(plan.unchanged_files),
            "conflicts": sorted(plan.conflicts.keys()),
            "autos": plan.auto_count,
            "blockers": plan.blocker_count,
            "remaps": plan.person_slot_remaps,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


# ---------------------------------------------------------------------------
# Group 1: Section 1 main example, swap, empty success set & immutability
# ---------------------------------------------------------------------------

class TestGroup1MainCaseAndSwap(unittest.TestCase):
    def test_01_main_case_all_states_disk_parity_and_swap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
            van_snap = _snapshot_tree(van)
            ma_snap = _snapshot_tree(ma)
            mb_snap = _snapshot_tree(mb)

            plan = mm.analyze_merge(van, ma, mb)
            plan_sig = _snapshot_plan_signature(plan)
            self.assertEqual(plan.auto_count, 2)
            self.assertEqual(plan.conflict_count, 2)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.unchanged_files, ["UI/same.dat"])

            # Unselected & partial selection -> unresolved, no preview snapshot
            for ch in ({}, {cid_theme: mm.CHOICE_A}, {cid_clash: mm.CHOICE_B}):
                ch_before = dict(ch)
                rep_u = mmpf.preflight_merge(plan, ch)
                self.assertEqual(rep_u.status, mmpf.STATUS_UNRESOLVED)
                self.assertFalse(rep_u.completed)
                self.assertIsNone(rep_u.final_diff_preview)
                self.assertEqual(ch, ch_before)

            # A / B -> 4 files, 13 B
            ch_ab = {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}
            ch_ab_before = dict(ch_ab)
            rep_ab = mmpf.preflight_merge(plan, ch_ab)
            self.assertEqual(rep_ab.status, mmpf.STATUS_PASSED)
            pv_ab = rep_ab.final_diff_preview
            assert pv_ab is not None
            self.assertEqual(pv_ab.written_count, 4)
            self.assertEqual(pv_ab.total_written_bytes, 13)
            self.assertEqual(pv_ab.added_count, 3)  # clash.png, empty.dat, note.txt
            self.assertEqual(pv_ab.modified_count, 1)  # theme.dat
            self.assertEqual(pv_ab.reverted_count, 0)
            self.assertEqual(pv_ab.dropped_count, 0)
            self.assertEqual(pv_ab.unchanged_count, 1)
            self.assertEqual(pv_ab.unchanged_rel_paths, ("UI/same.dat",))
            self.assertEqual(pv_ab.get_file("UI/empty.dat").output_size, 0)
            self.assertEqual(pv_ab.get_file("UI/empty.dat").baseline_state, mmpv.BASELINE_ABSENT)
            self.assertEqual(pv_ab.get_file("UI/Other/theme.dat").baseline_size, 4)
            self.assertEqual(pv_ab.get_file("UI/Other/theme.dat").baseline_sha256, _sha256_bytes(b"orig"))
            self.assertEqual(pv_ab.get_file("UI/Other/theme.dat").origin, mmpv.ORIGIN_WHOLE_A)
            self.assertEqual(pv_ab.get_file("UI/Face/clash.png").origin, mmpv.ORIGIN_WHOLE_B)
            self.assertEqual(ch_ab, ch_ab_before)
            out_ab = t / "out_ab"
            out_ab.mkdir()
            mm.export_merge(plan, ch_ab, out_ab)
            _assert_preview_matches_disk(self, pv_ab, out_ab)

            # B / A -> same paths & sizes, both conflict SHA-256 values changed
            ch_ba = {cid_theme: mm.CHOICE_B, cid_clash: mm.CHOICE_A}
            rep_ba = mmpf.preflight_merge(plan, ch_ba)
            pv_ba = rep_ba.final_diff_preview
            assert pv_ba is not None
            self.assertEqual(pv_ba.written_count, 4)
            self.assertEqual(pv_ba.total_written_bytes, 13)
            self.assertEqual(pv_ba.written_rel_paths, pv_ab.written_rel_paths)
            self.assertNotEqual(
                pv_ba.get_file("UI/Other/theme.dat").output_sha256,
                pv_ab.get_file("UI/Other/theme.dat").output_sha256,
            )
            self.assertNotEqual(
                pv_ba.get_file("UI/Face/clash.png").output_sha256,
                pv_ab.get_file("UI/Face/clash.png").output_sha256,
            )
            out_ba = t / "out_ba"
            out_ba.mkdir()
            mm.export_merge(plan, ch_ba, out_ba)
            _assert_preview_matches_disk(self, pv_ba, out_ba)

            # BASE / BASE -> 2 files, 4 B, theme reverted & clash dropped
            ch_bb = {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE}
            rep_bb = mmpf.preflight_merge(plan, ch_bb)
            pv_bb = rep_bb.final_diff_preview
            assert pv_bb is not None
            self.assertEqual(pv_bb.written_count, 2)
            self.assertEqual(pv_bb.total_written_bytes, 4)
            self.assertEqual(pv_bb.reverted_count, 1)
            self.assertEqual(pv_bb.dropped_count, 1)
            self.assertEqual(pv_bb.reverted_rel_paths, ("UI/Face/clash.png", "UI/Other/theme.dat"))
            self.assertEqual(pv_bb.get_file("UI/Other/theme.dat").action, mmpv.ACTION_REVERTED)
            self.assertEqual(pv_bb.get_file("UI/Face/clash.png").action, mmpv.ACTION_DROPPED)
            self.assertEqual(pv_bb.get_file("UI/same.dat").action, mmpv.ACTION_UNCHANGED)
            out_bb = t / "out_bb"
            out_bb.mkdir()
            mm.export_merge(plan, ch_bb, out_bb)
            _assert_preview_matches_disk(self, pv_bb, out_bb)

            # A/B physical swap with equivalent inverted choices produces identical output bytes & hashes
            plan_sw = mm.analyze_merge(van, mb, ma)
            rep_sw = mmpf.preflight_merge(plan_sw, {cid_theme: mm.CHOICE_B, cid_clash: mm.CHOICE_A})
            pv_sw = rep_sw.final_diff_preview
            assert pv_sw is not None
            self.assertEqual(pv_sw.written_rel_paths, pv_ab.written_rel_paths)
            self.assertEqual(pv_sw.total_written_bytes, pv_ab.total_written_bytes)
            for rel in pv_ab.written_rel_paths:
                self.assertEqual(pv_sw.get_file(rel).output_sha256, pv_ab.get_file(rel).output_sha256)
                self.assertEqual(pv_sw.get_file(rel).output_size, pv_ab.get_file(rel).output_size)

            # Input trees and plan remain completely untouched
            self.assertEqual(_snapshot_tree(van), van_snap)
            self.assertEqual(_snapshot_tree(ma), ma_snap)
            self.assertEqual(_snapshot_tree(mb), mb_snap)
            self.assertEqual(_snapshot_plan_signature(plan), plan_sig)

    def test_02_successful_empty_set_distinguished_from_no_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
            (mb / "romfs/UI/note.txt").unlink()
            (ma / "romfs/UI/empty.dat").unlink()

            plan = mm.analyze_merge(van, ma, mb)
            choices = {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE}
            rep = mmpf.preflight_merge(plan, choices)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            pv = rep.final_diff_preview
            self.assertIsNotNone(pv)
            assert pv is not None
            self.assertEqual(pv.written_count, 0)
            self.assertEqual(pv.total_written_bytes, 0)
            self.assertEqual(pv.omitted_count, 2)
            self.assertEqual(pv.reverted_count, 1)
            self.assertEqual(pv.dropped_count, 1)
            self.assertEqual(pv.unchanged_count, 1)
            self.assertIn("空集", pv.summary_text())
            self.assertIn("恢复原版", pv.get_file("UI/Other/theme.dat").format_detail_text())
            self.assertIn("放弃新增", pv.get_file("UI/Face/clash.png").format_detail_text())

            out_dir = t / "out_empty"
            out_dir.mkdir()
            mm.export_merge(plan, choices, out_dir)
            _assert_preview_matches_disk(self, pv, out_dir)

    def test_03_omitted_wording_distinguishes_reverted_and_dropped_preserving_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
            plan = mm.analyze_merge(van, ma, mb)
            choices = {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE}
            rep = mmpf.preflight_merge(plan, choices)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            # Original reverted_paths contract preserved unchanged
            self.assertEqual(rep.reverted_paths, ("UI/Face/clash.png", "UI/Other/theme.dat"))
            self.assertIn("省略写出 2 个（恢复原版 1、放弃新增 1）", rep.summary_text)
            self.assertNotIn("恢复原版省略", rep.summary_text)
            copy_txt = rep.to_copyable_text()
            self.assertIn("省略写出文件数：2（恢复原版 1 · 放弃新增 1）", copy_txt)
            self.assertIn("预计省略写出清单：", copy_txt)
            self.assertIn("= UI/Face/clash.png [放弃新增]", copy_txt)
            self.assertIn("= UI/Other/theme.dat [恢复原版]", copy_txt)
            self.assertNotIn("恢复原版省略", copy_txt)


# ---------------------------------------------------------------------------
# Group 2: Auto matrix, edge paths, baseline states & snapshot isolation
# ---------------------------------------------------------------------------

class TestGroup2AutoMatrixEdgePathsAndImmutability(unittest.TestCase):
    def test_01_auto_matrix_unicode_spaces_same_name_and_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb = t / "van", t / "A", t / "B"
            for r in (van, ma, mb):
                (r / "romfs").mkdir(parents=True, exist_ok=True)
            _write_bytes(van, "GameData/Dummy.bin", b"\x00" * 16)

            # Auto copy A, auto copy B, copy_same, equal-to-vanilla unchanged, 0B modified->nonempty,
            # Chinese & spaces, same filename in different dirs
            _write_bytes(ma, "UI/auto_a.bin", b"AAA")
            _write_bytes(mb, "UI/auto_b.bin", b"BBBB")
            _write_bytes(ma, "UI/same_add.bin", b"SAME2")
            _write_bytes(mb, "UI/same_add.bin", b"SAME2")
            _write_bytes(van, "UI/eq_van.bin", b"VAN")
            _write_bytes(ma, "UI/eq_van.bin", b"VAN")
            _write_bytes(van, "UI/zero_base.bin", b"")
            _write_bytes(ma, "UI/zero_base.bin", b"NZ")
            _write_bytes(van, "UI/中文 目录/配置 文件.txt", b"old")
            _write_bytes(mb, "UI/中文 目录/配置 文件.txt", "new 中文".encode("utf-8"))
            _write_bytes(ma, "UI/dir1/dup.dat", b"D1")
            _write_bytes(mb, "UI/dir2/dup.dat", b"D2")

            plan = mm.analyze_merge(van, ma, mb)
            choices: dict[str, str] = {}
            rep = mmpf.preflight_merge(plan, choices)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            pv = rep.final_diff_preview
            assert pv is not None

            # Stable sort by full relative path & unique keys
            rels = [e.rel_path for e in pv.files]
            self.assertEqual(rels, sorted(set(rels)))
            self.assertEqual(pv.get_file("UI/auto_a.bin").origin, mmpv.ORIGIN_WHOLE_A)
            self.assertEqual(pv.get_file("UI/auto_b.bin").origin, mmpv.ORIGIN_WHOLE_B)
            self.assertEqual(pv.get_file("UI/same_add.bin").origin, mmpv.ORIGIN_WHOLE_SAME)
            self.assertEqual(pv.get_file("UI/eq_van.bin").action, mmpv.ACTION_UNCHANGED)
            # 0 B baseline distinguished from absent
            zb = pv.get_file("UI/zero_base.bin")
            self.assertEqual(zb.baseline_state, mmpv.BASELINE_PRESENT)
            self.assertEqual(zb.baseline_size, 0)
            self.assertEqual(zb.baseline_size_display, "0 B")
            self.assertEqual(zb.action, mmpv.ACTION_MODIFIED)
            self.assertEqual(zb.size_delta, 2)
            # Different dirs same filename stay distinct
            self.assertNotEqual(
                pv.get_file("UI/dir1/dup.dat").output_sha256,
                pv.get_file("UI/dir2/dup.dat").output_sha256,
            )

            # Default filter folds unchanged; explicit unchanged filter reveals it; totals unchanged
            default_hits = pv.filter_files()
            self.assertFalse(any(e.unchanged for e in default_hits))
            unch_hits = pv.filter_files(actions=(mmpv.ACTION_UNCHANGED,))
            self.assertEqual([e.rel_path for e in unch_hits], ["UI/eq_van.bin"])
            self.assertEqual(len(pv.filter_files(keyword="dup.dat")), 2)
            self.assertEqual(len(pv.filter_files(keyword="配置 文件")), 1)
            self.assertEqual(pv.unchanged_count, 1)

            # Mutating external choices dict never mutates existing snapshot
            choices["UI/injected"] = "B"
            self.assertEqual(pv.written_count, 7)
            self.assertEqual(pv.get_file("UI/auto_a.bin").origin, mmpv.ORIGIN_WHOLE_A)

            # Unchanged entry without reliable baseline digest marks unavailable without reading disk
            plan_no_dig = copy.copy(plan)
            plan_no_dig.vanilla_files = {k: v for k, v in plan.vanilla_files.items() if k != "UI/eq_van.bin"}
            prep = mm._prepare_merge_outputs(plan_no_dig, {}, for_export=False)
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not read disk")):
                pv_nodig = mmpv.build_final_diff_preview(plan_no_dig, {}, prep, snapshot_key="nodig")
            eq_ent = pv_nodig.get_file("UI/eq_van.bin")
            self.assertEqual(eq_ent.baseline_state, mmpv.BASELINE_UNKNOWN)
            self.assertFalse(eq_ent.baseline_digest_available)
            self.assertEqual(eq_ent.baseline_size_display, "不可用")
            self.assertIn("不可用", eq_ent.format_detail_text())

            out_dir = t / "out_g2"
            out_dir.mkdir()
            mm.export_merge(plan, {}, out_dir)
            _assert_preview_matches_disk(self, pv, out_dir)


# ---------------------------------------------------------------------------
# Group 3: Mixed types, BIN multi-conflict w/ partial BASE, compressed rebuild,
#          Person/Reliance actual remap, external baseline & warnings
# ---------------------------------------------------------------------------

class TestGroup3MixedTypesRemapsExternalBaselineAndWarnings(unittest.TestCase):
    def _require_real(self) -> None:
        if not _has_real_bins():
            self.skipTest("Local GameData fixtures unavailable")

    def test_01_mixed_rebuild_partial_base_person_remap_external_face_and_warnings(self) -> None:
        self._require_real()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            ma = t / "ma"
            mb = t / "mb"
            ext_romfs = t / "ext_romfs"

            # 1) Plain resource
            _write_bytes(ma, "UI/mix_res.txt", b"mix-res-a")

            # 2) BIN multi-conflict (Item.bin): one conflict chosen BASE, one chosen A, plus one auto edit
            item_orig = gb.read_bin(VAN_GD / "Item.bin")
            ia, ib = copy.deepcopy(item_orig), copy.deepcopy(item_orig)
            rows_a = {r.key: r for r in ia.table("アイテム").rows if r.key}
            rows_b = {r.key: r for r in ib.table("アイテム").rows if r.key}
            base_pow = int(rows_a["IID_鉄の剣"].values["威力"])
            base_hit = int(rows_a["IID_鉄の剣"].values["命中"])
            base_wt = int(rows_a["IID_鉄の剣"].values["重さ"])
            rows_a["IID_鉄の剣"].values["威力"] = base_pow + 1
            rows_b["IID_鉄の剣"].values["威力"] = base_pow + 2
            rows_a["IID_鉄の剣"].values["命中"] = base_hit + 5
            rows_b["IID_鉄の剣"].values["命中"] = base_hit + 10
            rows_a["IID_鉄の剣"].values["重さ"] = base_wt + 1  # auto A
            _write_bin(ma, "Item.bin", ia)
            _write_bin(mb, "Item.bin", ib)
            cid_pow = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            cid_hit = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "命中")

            # 3) Compressed MSBT cross-source rebuild (label0 -> A, label1 -> B)
            sample_msbt = next(iter(sorted((ROOT / "CNzh").glob("*.msbt.zst"))), None) if (ROOT / "CNzh").is_dir() else None
            msbt_rel = ""
            msbt_cids: list[str] = []
            if sample_msbt is not None:
                msbt_rel = f"Msg/CNzh/{sample_msbt.name}"
                base_doc = msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                lbls = sorted(base_doc.labels)
                if len(lbls) >= 2:
                    doc_a = msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                    doc_b = msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                    doc_a.txt_entries[doc_a.labels[lbls[0]]] = "P3J甲0".encode("utf-8") + b"\x00"
                    doc_b.txt_entries[doc_b.labels[lbls[0]]] = "P3J乙0".encode("utf-8") + b"\x00"
                    doc_a.txt_entries[doc_a.labels[lbls[1]]] = "P3J甲1".encode("utf-8") + b"\x00"
                    doc_b.txt_entries[doc_b.labels[lbls[1]]] = "P3J乙1".encode("utf-8") + b"\x00"
                    _write_bytes(ma, msbt_rel, msb.compress_msbt_doc(doc_a, level=1))
                    _write_bytes(mb, msbt_rel, msb.compress_msbt_doc(doc_b, level=1))
                    msbt_cids = [
                        mmm.make_msbt_conflict_id(msbt_rel, lbls[0]),
                        mmm.make_msbt_conflict_id(msbt_rel, lbls[1]),
                    ]

            # 4) Terrain introducing unknown TID -> PASSED_WITH_WARNINGS still produces full preview
            sample_terr = next(iter(sorted((VAN_GD / "Terrains").glob("*.txt"))), None) if (VAN_GD / "Terrains").is_dir() else None
            terr_rel = ""
            if sample_terr is not None:
                terr_rel = f"GameData/Terrains/{sample_terr.name}"
                td = json.loads(sample_terr.read_text(encoding="utf-8"))
                td["unders"][0] = "TID_P3J_WARN_UNKNOWN"
                _write_bytes(ma, terr_rel, json.dumps(td, ensure_ascii=False).encode("utf-8"))

            # 5) Person + Reliance actual 通し番号 remap
            has_person_msbt = (ROOT / "CNzh" / "Person.msbt.zst").is_file()
            if has_person_msbt:
                sa = pc.PersonConfigSession(ROOT)
                sa.clone_or_create_person(
                    "PID_カイ", "PID_P3J_HeroA", name_zh="预览甲", short_ident="P3JA", allocate_serial=True
                )
                sb = pc.PersonConfigSession(ROOT)
                sb.clone_or_create_person(
                    "PID_セオドラ", "PID_P3J_HeroB", name_zh="预览乙", short_ident="P3JB", allocate_serial=True
                )
                _write_bin(ma, "Person.bin", sa.cur_bins["person"])
                _write_bin(ma, "Reliance.bin", sa.cur_bins["reliance"])
                _write_bin(mb, "Person.bin", sb.cur_bins["person"])
                _write_bin(mb, "Reliance.bin", sb.cur_bins["reliance"])

            # 6) External baseline Face pack (use external romfs_root with mini vanilla lacking Face0.arc.zst)
            face0_src = ROOT / "Layout/Textures/Face0.arc.zst"
            has_face = face0_src.is_file()
            if has_face:
                f_van = mmf.parse_face_arc_strict(face0_src.read_bytes(), rel_path="Layout/Textures/Face0.arc.zst", side_label="原版")
                if len(f_van.bntx.texture_order) >= 2:
                    t0_n, t1_n = f_van.bntx.texture_order[:2]
                    ff = dict(f_van.bntx.texture_by_name)
                    fa_list = [dc_replace(ff[t1_n], name=t0_n) if n == t0_n else ff[n] for n in f_van.bntx.texture_order]
                    bntx_f = mmf.build_bntx_lossless(f_van.bntx, fa_list, rel_path="Layout/Textures/Face0.arc.zst")
                    ents_f = dict(f_van.other_entries)
                    ents_f[mmf.TARGET_BNTX_ENTRY] = bntx_f
                    sarc_f = mmf.build_sarc_lossless(ents_f, align=f_van.sarc_align, sarc_version=f_van.sarc_version, hash_key=f_van.sarc_hash_key)
                    _write_bytes(ma, "Layout/Textures/Face0.arc.zst", mmf._compress_zstd(sarc_f, level=1))
                    # Copy baseline Face0 to external romfs_root
                    ext_f = ext_romfs / "romfs/Layout/Textures/Face0.arc.zst"
                    ext_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(face0_src, ext_f)
                else:
                    has_face = False

            # Copy minimal vanilla WITHOUT Face0.arc.zst to verify external romfs_root baseline
            mini_van = t / "mini_van"
            _make_mini_vanilla_gd(mini_van, ("Item.bin", "Person.bin", "Reliance.bin", "Terrain.bin", "Job.bin", "Skill.bin", "Legion.bin", "Growth.bin", "Costume.bin"))
            if msbt_rel:
                shutil.copy2(ROOT / "CNzh" / sample_msbt.name, _write_bytes(mini_van, msbt_rel, b"").parent / sample_msbt.name)
            if terr_rel:
                shutil.copy2(VAN_GD / "Terrains" / sample_terr.name, _write_bytes(mini_van, terr_rel, b"").parent / sample_terr.name)

            plan = mm.analyze_merge(mini_van, ma, mb, romfs_root=ext_romfs if has_face else None)
            self.assertEqual(plan.blocker_count, 0, msg=[b.reason for b in plan.blockers])

            choices = {cid: mm.CHOICE_A for cid in plan.conflicts}
            choices[cid_pow] = mm.CHOICE_BASE  # partial BASE alongside auto + A
            choices[cid_hit] = mm.CHOICE_A
            if len(msbt_cids) == 2:
                choices[msbt_cids[0]] = mm.CHOICE_A
                choices[msbt_cids[1]] = mm.CHOICE_B

            rep = mmpf.preflight_merge(plan, choices, romfs_root=ext_romfs if has_face else None)
            if terr_rel:
                self.assertEqual(rep.status, mmpf.STATUS_PASSED_WITH_WARNINGS)
            else:
                self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            self.assertTrue(rep.is_passed)
            pv = rep.final_diff_preview
            self.assertIsNotNone(pv)
            assert pv is not None

            # Item.bin: partial BASE still written, marked merged_rebuild (never whole_a)
            item_ent = pv.get_file("GameData/Item.bin")
            assert item_ent is not None
            self.assertTrue(item_ent.written)
            self.assertEqual(item_ent.origin, mmpv.ORIGIN_MERGED_REBUILD)
            self.assertEqual(item_ent.choice_base_count, 1)
            self.assertIn("混合决策提示", item_ent.format_detail_text())

            # MSBT compressed container rebuilt (mixed A+B)
            if len(msbt_cids) == 2:
                msbt_ent = pv.get_file(msbt_rel)
                assert msbt_ent is not None
                self.assertTrue(msbt_ent.written)
                self.assertEqual(msbt_ent.origin, mmpv.ORIGIN_MERGED_REBUILD)
                self.assertEqual(msbt_ent.choice_a_count, 1)
                self.assertEqual(msbt_ent.choice_b_count, 1)

            # Person/Reliance actual remap
            if has_person_msbt:
                self.assertTrue(pv.person_slot_remaps)
                p_ent = pv.get_file("GameData/Person.bin")
                assert p_ent is not None
                self.assertTrue(p_ent.person_slot_remaps)
                self.assertIn("实际角色通行编号重排", p_ent.format_detail_text())

            # External baseline recorded cleanly for Face0.arc.zst
            if has_face:
                f_ent = pv.get_file("Layout/Textures/Face0.arc.zst")
                assert f_ent is not None
                self.assertEqual(f_ent.baseline_state, mmpv.BASELINE_PRESENT)
                self.assertEqual(f_ent.baseline_size, face0_src.stat().st_size)
                self.assertEqual(f_ent.baseline_sha256, _sha256_bytes(face0_src.read_bytes()))
                self.assertIn("外置只读 RomFS", f_ent.baseline_source_label)

            out_dir = t / "out_mix"
            out_dir.mkdir()
            mm.export_merge(plan, choices, out_dir, romfs_root=ext_romfs if has_face else None)
            _assert_preview_matches_disk(self, pv, out_dir)
            print(
                f"[perf] Phase 3J mixed preview: {pv.written_count} written files, "
                f"{pv.total_written_bytes} B, preflight={rep.elapsed_ms:.1f} ms"
            )

    def test_02_msbt_base_absent_and_coexisting_base_wording(self) -> None:
        sample_msbt = next(iter(sorted((ROOT / "CNzh").glob("*.msbt.zst"))), None) if (ROOT / "CNzh").is_dir() else None
        if sample_msbt is None:
            self.skipTest("Local CNzh MSBT fixtures unavailable")

        rel_m = f"Msg/CNzh/{sample_msbt.name}"
        base_bytes = sample_msbt.read_bytes()

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Case A: Vanilla-absent MSBT; new label conflict -> BASE (drop added), plus another auto-added label kept
            van_a, ma_a, mb_a = t / "van_a", t / "ma_a", t / "mb_a"
            for r in (van_a, ma_a, mb_a):
                (r / "romfs").mkdir(parents=True, exist_ok=True)
            _write_bytes(van_a, "GameData/Dummy.bin", b"\x00" * 16)
            doc_a1 = msbt.load_doc_bytes(base_bytes, compressed=True)
            doc_b1 = msbt.load_doc_bytes(base_bytes, compressed=True)
            doc_a1._set_blob("P3J_DROP_CONF", "甲冲突".encode("utf-8") + b"\x00")
            doc_b1._set_blob("P3J_DROP_CONF", "乙冲突".encode("utf-8") + b"\x00")
            doc_a1._set_blob("P3J_KEEP_AUTO", "甲保留".encode("utf-8") + b"\x00")
            _write_bytes(ma_a, rel_m, msb.compress_msbt_doc(doc_a1, level=1))
            _write_bytes(mb_a, rel_m, msb.compress_msbt_doc(doc_b1, level=1))
            plan_a = mm.analyze_merge(van_a, ma_a, mb_a)
            ch_a = {cid: mm.CHOICE_BASE for cid in plan_a.conflicts}
            rep_a = mmpf.preflight_merge(plan_a, ch_a)
            self.assertEqual(rep_a.status, mmpf.STATUS_PASSED)
            pv_a = rep_a.final_diff_preview
            assert pv_a is not None
            ent_a = pv_a.get_file(rel_m)
            assert ent_a is not None
            self.assertTrue(ent_a.written)
            self.assertEqual(ent_a.action, mmpv.ACTION_ADDED)
            self.assertIn("放弃新增", ent_a.outcome_summary)
            self.assertNotIn("恢复原版", ent_a.outcome_summary)
            det_a = ent_a.format_detail_text()
            self.assertIn("混合决策提示：本文件含单项放弃新增 (BASE) 决策", det_a)
            self.assertIn("BASE=1（放弃新增 1）", det_a)
            out_a = t / "out_a"
            out_a.mkdir()
            mm.export_merge(plan_a, ch_a, out_a)
            _assert_preview_matches_disk(self, pv_a, out_a)

            # Case B: Vanilla-present MSBT; existing label conflict -> BASE (revert),
            # new label conflict -> BASE (drop added), plus one auto-modified label kept
            van_b, ma_b, mb_b = t / "van_b", t / "ma_b", t / "mb_b"
            for r in (van_b, ma_b, mb_b):
                (r / "romfs").mkdir(parents=True, exist_ok=True)
            _write_bytes(van_b, "GameData/Dummy.bin", b"\x00" * 16)
            _write_bytes(van_b, rel_m, base_bytes)
            base_doc = msbt.load_doc_bytes(base_bytes, compressed=True)
            lbls = sorted(base_doc.labels)
            self.assertGreaterEqual(len(lbls), 2)
            lbl_exist_conf, lbl_auto_mod = lbls[0], lbls[1]
            doc_a2 = msbt.load_doc_bytes(base_bytes, compressed=True)
            doc_b2 = msbt.load_doc_bytes(base_bytes, compressed=True)
            doc_a2._set_blob(lbl_exist_conf, "既有甲".encode("utf-8") + b"\x00")
            doc_b2._set_blob(lbl_exist_conf, "既有乙".encode("utf-8") + b"\x00")
            doc_a2._set_blob("P3J_NEW_DROP", "新增甲".encode("utf-8") + b"\x00")
            doc_b2._set_blob("P3J_NEW_DROP", "新增乙".encode("utf-8") + b"\x00")
            doc_a2._set_blob(lbl_auto_mod, "自动保留".encode("utf-8") + b"\x00")
            _write_bytes(ma_b, rel_m, msb.compress_msbt_doc(doc_a2, level=1))
            _write_bytes(mb_b, rel_m, msb.compress_msbt_doc(doc_b2, level=1))
            plan_b = mm.analyze_merge(van_b, ma_b, mb_b)
            ch_b = {cid: mm.CHOICE_BASE for cid in plan_b.conflicts}
            rep_b = mmpf.preflight_merge(plan_b, ch_b)
            self.assertEqual(rep_b.status, mmpf.STATUS_PASSED)
            pv_b = rep_b.final_diff_preview
            assert pv_b is not None
            ent_b = pv_b.get_file(rel_m)
            assert ent_b is not None
            self.assertTrue(ent_b.written)
            self.assertEqual(ent_b.action, mmpv.ACTION_MODIFIED)
            self.assertIn("恢复原版与放弃新增", ent_b.outcome_summary)
            det_b = ent_b.format_detail_text()
            self.assertIn("混合决策提示：本文件同时含单项恢复原版与放弃新增 (BASE) 决策", det_b)
            self.assertIn("BASE=2（恢复原版 1、放弃新增 1）", det_b)
            out_b = t / "out_b"
            out_b.mkdir()
            mm.export_merge(plan_b, ch_b, out_b)
            _assert_preview_matches_disk(self, pv_b, out_b)


# ---------------------------------------------------------------------------
# Group 4: Failure states, cancel/retry & post-preflight source drift
# ---------------------------------------------------------------------------

class TestGroup4FailureStatesCancelRetryAndPostPreflightDrift(unittest.TestCase):
    def test_01_all_non_passing_states_publish_no_preview_and_drift_blocks_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
            plan = mm.analyze_merge(van, ma, mb)

            # Unresolved
            self.assertIsNone(mmpf.preflight_merge(plan, {}).final_diff_preview)
            # Invalid choice value
            self.assertIsNone(mmpf.preflight_merge(plan, {cid_theme: "INVALID", cid_clash: "A"}).final_diff_preview)
            # Unknown conflict ID
            self.assertIsNone(
                mmpf.preflight_merge(plan, {cid_theme: "A", cid_clash: "B", "unknown:cid": "A"}).final_diff_preview
            )
            # Cancel before/during preview build
            ev = threading.Event()
            ev.set()
            with self.assertRaises(mm.MergeCancelledError):
                mmpf.preflight_merge(plan, {cid_theme: "A", cid_clash: "B"}, cancel_event=ev)

            # Retry cleanly after cancel succeeds
            rep_ok = mmpf.preflight_merge(plan, {cid_theme: "A", cid_clash: "B"})
            self.assertEqual(rep_ok.status, mmpf.STATUS_PASSED)
            self.assertIsNotNone(rep_ok.final_diff_preview)

            # Mutate source AFTER passing preflight -> export MUST block with zero target pollution
            (mb / "romfs/UI/note.txt").write_bytes(b"note-drifted")
            rep_drift = mmpf.preflight_merge(plan, {cid_theme: "A", cid_clash: "B"})
            self.assertEqual(rep_drift.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertIsNone(rep_drift.final_diff_preview)
            out_dir = t / "out_drift"
            out_dir.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {cid_theme: "A", cid_clash: "B"}, out_dir)
            self.assertEqual(list(out_dir.iterdir()), [])

    def test_02_blocker_path_collision_and_validation_failure_publish_no_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Path collision (file vs dir)
            van, ma, mb = t / "van", t / "ma", t / "mb"
            for r in (van, ma, mb):
                (r / "romfs").mkdir(parents=True, exist_ok=True)
            _write_bytes(van, "GameData/Dummy.bin", b"\x00" * 16)
            _write_bytes(ma, "UI/conflict", b"file")
            _write_bytes(mb, "UI/conflict/inner.txt", b"dir")
            plan_col = mm.analyze_merge(van, ma, mb)
            rep_col = mmpf.preflight_merge(plan_col, {})
            self.assertEqual(rep_col.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertIsNone(rep_col.final_diff_preview)

            # Blocker (invalid new bin)
            van2, ma2, mb2 = t / "van2", t / "ma2", t / "mb2"
            for r in (van2, ma2, mb2):
                (r / "romfs").mkdir(parents=True, exist_ok=True)
            _write_bytes(van2, "GameData/Dummy.bin", b"\x00" * 16)
            _write_bytes(ma2, "GameData/BrokenNew.bin", b"not-a-bin")
            plan_blk = mm.analyze_merge(van2, ma2, mb2)
            self.assertGreater(plan_blk.blocker_count, 0)
            rep_blk = mmpf.preflight_merge(plan_blk, {})
            self.assertEqual(rep_blk.status, mmpf.STATUS_BLOCKED)
            self.assertIsNone(rep_blk.final_diff_preview)

            # Validation failure (stage 5 diagnostic error)
            if _has_real_bins():
                van3 = _make_mini_vanilla_gd(t / "van3", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
                orig = gb.read_bin(van3 / "romfs/GameData/Dispos/SC13_11.bin")
                ba = copy.deepcopy(orig)
                row = next(r for r in next(g for g in ba.table("配置").groups if g.name == "Enemy").rows if r.excel_row == 23)
                row.values["攻撃"] = "AI_AT_ItemHolder"
                row.values["攻撃引数"] = "IID_P3J_MISSING"
                ma3, mb3 = t / "ma3", t / "mb3"
                _write_bin(ma3, "Dispos/SC13_11.bin", ba)
                (mb3 / "romfs").mkdir(parents=True, exist_ok=True)
                plan_v = mm.analyze_merge(van3, ma3, mb3)
                rep_v = mmpf.preflight_merge(plan_v, {})
                self.assertEqual(rep_v.status, mmpf.STATUS_VALIDATION_FAILED)
                self.assertIsNone(rep_v.final_diff_preview)

    def test_03_build_report_never_publishes_preview_for_non_passed_status(self) -> None:
        dummy_pv = mmpv.FinalDiffPreviewSnapshot(
            snapshot_key="k",
            files=(),
            written_count=0,
            total_written_bytes=0,
            added_count=0,
            modified_count=0,
            reverted_count=0,
            dropped_count=0,
            omitted_count=0,
            unchanged_count=0,
            total_files_in_snapshot=0,
            written_rel_paths=(),
            reverted_rel_paths=(),
            unchanged_rel_paths=(),
            person_slot_remaps=(),
            scope_notice="",
        )
        rep = mmpf._build_report(
            status=mmpf.STATUS_VALIDATION_FAILED,
            completed=True,
            build_completed=True,
            content_validated=True,
            aborted_stage=mmpf.STAGE_VALIDATION,
            executed_stages=mmpf.ALL_PREFLIGHT_STAGES,
            skipped_stages=(),
            snapshot_key="k",
            issues=[],
            short_error_summary="err",
            summary_text="err",
            total_files_count=1,
            conflict_count=0,
            chosen_count=0,
            final_diff_preview=dummy_pv,
        )
        self.assertIsNone(rep.final_diff_preview)


# ---------------------------------------------------------------------------
# Group 5: Single build, zero write, no heavy payloads / mutable containers
# ---------------------------------------------------------------------------

class TestGroup5SingleBuildZeroWriteNoPayloadAndPerf(unittest.TestCase):
    def test_01_single_build_zero_write_browse_no_rebuild_export_rebuilds_and_no_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
            plan = mm.analyze_merge(van, ma, mb)
            choices = {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}

            import mod_merge_export as mm_export

            calls: list[bool] = []
            orig_prep = mm_export._prepare_merge_outputs

            def _counting_prep(*args, **kwargs):
                calls.append(bool(kwargs.get("for_export", True)))
                return orig_prep(*args, **kwargs)

            with mock.patch.object(mm_export, "_prepare_merge_outputs", side_effect=_counting_prep), \
                 mock.patch("tempfile.mkdtemp", side_effect=AssertionError("preflight must not create temp dirs")):
                rep = mmpf.preflight_merge(plan, choices)

            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            self.assertEqual(calls, [False])  # Single build, for_export=False
            pv = rep.final_diff_preview
            assert pv is not None

            # Deep immutability & zero heavy payload check
            _assert_immutable_no_payload(pv, forbid_mutable_containers=True)
            _assert_immutable_no_payload(rep, forbid_mutable_containers=False)

            # Browsing, filtering, formatting trigger 0 builds and 0 disk reads
            with mock.patch.object(mm_export, "_prepare_merge_outputs", side_effect=AssertionError("must not rebuild")), \
                 mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not read disk")):
                self.assertEqual(len(pv.filter_files(keyword="clash")), 1)
                self.assertEqual(len(pv.filter_files(include_unchanged=True)), 5)
                self.assertIn("SHA-256", pv.get_file("UI/Face/clash.png").format_detail_text())
                self.assertIn("最终差分", pv.to_copyable_text())
                self.assertIn("最终差分预览摘要", rep.to_copyable_text())

            # Export independently rebuilds once with for_export=True
            out_dir = t / "out_g5"
            out_dir.mkdir()
            calls.clear()
            with mock.patch.object(mm_export, "_prepare_merge_outputs", side_effect=_counting_prep):
                mm.export_merge(plan, choices, out_dir)
            self.assertEqual(calls, [True])
            _assert_preview_matches_disk(self, pv, out_dir)


# ---------------------------------------------------------------------------
# Group 6: Real Tk GUI smoke test
# ---------------------------------------------------------------------------

class TestGroup6RealTkGuiSmoke(unittest.TestCase):
    def test_01_real_tk_preview_flow_filters_locate_lifecycle_and_export(self) -> None:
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
        okcancel_calls: list[tuple[str, str]] = []

        def _fake_info(title, msg, **_kw):
            info_calls.append((str(title), str(msg)))
            return "ok"

        def _fake_okcancel(title, msg, **_kw):
            okcancel_calls.append((str(title), str(msg)))
            return True

        def _fail_unexpected(title, msg, **_kw):
            raise AssertionError(f"Unexpected dialog: {title}: {msg}")

        try:
            apply_mod_theme(root, "dark")
            with tempfile.TemporaryDirectory() as tmp, \
                 mock.patch.object(messagebox, "showinfo", side_effect=_fake_info), \
                 mock.patch.object(messagebox, "showerror", side_effect=_fail_unexpected), \
                 mock.patch.object(messagebox, "showwarning", side_effect=_fail_unexpected), \
                 mock.patch.object(messagebox, "askokcancel", side_effect=_fake_okcancel):
                t = Path(tmp)
                van, ma, mb, cid_theme, cid_clash = _make_section1_fixture(t)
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
                frame._plan = plan
                frame._choices = {}
                frame._refresh_summary_and_views()
                root.update_idletasks()

                copy_calls: list[tuple[str, str]] = []

                def _mock_copy(text: str, notice: str) -> None:
                    copy_calls.append((text, notice))

                # P3-01 regression: unresolved conflict report -> copy_selected allowed while fresh,
                # blocked after resolving conflicts marks old report stale (never touches system clipboard).
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=True))
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_UNRESOLVED)
                w_unres = frame._preflight_report_widgets
                iss_iids = w_unres["issue_tree"].get_children()
                self.assertEqual(len(iss_iids), 2)
                w_unres["issue_tree"].selection_set(iss_iids[0])
                w_unres["on_iss_sel"]()
                self.assertEqual(str(w_unres["copy_selected_btn"].cget("state")), "normal")
                with mock.patch.object(frame, "_copy_text_to_clipboard", side_effect=_mock_copy):
                    w_unres["copy_selected_cb"]()
                self.assertEqual(len(copy_calls), 1)
                self.assertIn("冲突尚未选择处理方式", copy_calls[0][0])

                # Complete choices on main table -> old unresolved report becomes stale & copy_selected disabled/blocked
                frame.item_tree.selection_set(cid_theme)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)
                frame.item_tree.selection_set(cid_clash)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertTrue(frame._preflight_stale)
                self.assertEqual(str(w_unres["copy_selected_btn"].cget("state")), "disabled")
                self.assertEqual(str(w_unres["copy_all_btn"].cget("state")), "disabled")
                self.assertEqual(str(w_unres["copy_filtered_btn"].cget("state")), "disabled")
                copy_calls.clear()
                with mock.patch.object(frame, "_copy_text_to_clipboard", side_effect=_mock_copy):
                    w_unres["copy_selected_cb"]()
                    w_unres["copy_all_cb"]()
                    w_unres["copy_filtered_cb"]()
                self.assertEqual(copy_calls, [])

                # Preflight -> opens/switches report dialog on final diff tab for STATUS_PASSED
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=True))
                self.assertEqual(str(frame._preflight_preview_btn.cget("state")), "normal")
                w = frame._preflight_report_widgets
                nb = w["notebook"]
                frame.open_preflight_report_dialog(initial_tab="preview")
                self.assertEqual(nb.index(nb.select()), 1)

                pv_tree = w["preview_file_tree"]
                # Unchanged folded by default (4 written shown)
                self.assertEqual(len(pv_tree.get_children()), 4)
                # Expand unchanged -> 5 shown
                w["preview_show_unchanged_var"].set(True)
                frame._refresh_preview_file_list()
                self.assertEqual(len(pv_tree.get_children()), 5)
                # Search by full SHA-256 of clash.png (B = IMG_B)
                clash_sha = _sha256_bytes(b"IMG_B")
                w["preview_kw_var"].set(clash_sha)
                root.update_idletasks()
                self.assertEqual(pv_tree.get_children(), ("UI/Face/clash.png",))
                # Select row & verify full 64-char SHA-256 in detail text
                pv_tree.selection_set("UI/Face/clash.png")
                w["on_pv_file_sel"]()
                det_content = w["preview_detail_text"].get("1.0", "end")
                self.assertIn(clash_sha, det_content)
                self.assertIn("本文件写出结果", det_content)
                self.assertIn("相关自动合并项与冲突决策", det_content)
                # Reset search
                w["preview_kw_var"].set("")
                w["preview_show_unchanged_var"].set(False)
                frame._refresh_preview_file_list()

                # Action filter: 仅新增 -> 3 items
                w["preview_action_var"].set("仅新增")
                frame._refresh_preview_file_list()
                self.assertEqual(len(pv_tree.get_children()), 3)
                w["preview_action_var"].set("全部")
                frame._refresh_preview_file_list()

                # Locate conflict under hiding keyword filter -> relaxes filter & selects exact conflict
                frame._keyword_var.set("NO_SUCH_FILTER_XYZ")
                frame._refresh_item_tree()
                self.assertEqual(len(frame.item_tree.get_children()), 0)
                loc_ok = frame.locate_preview_conflict("UI/Face/clash.png", cid_clash)
                self.assertTrue(loc_ok["located"])
                self.assertEqual(frame.item_tree.selection(), (cid_clash,))
                self.assertTrue(frame.restore_saved_filters())
                frame._keyword_var.set("")
                frame._refresh_item_tree()

                # No-conflict file (auto UI/note.txt) explains why without guessing
                loc_auto = frame.locate_preview_file("UI/note.txt")
                self.assertFalse(loc_auto["located"])
                self.assertEqual(loc_auto["mode"], "no_conflict")

                # Re-opening dialog raises & switches tab cleanly
                win1 = frame._preflight_report_win
                win2 = frame.open_preflight_report_dialog(initial_tab="issues")
                self.assertIs(win1, win2)
                self.assertEqual(nb.index(nb.select()), 0)
                win3 = frame.open_preflight_report_dialog(initial_tab="preview")
                self.assertIs(win1, win3)
                self.assertEqual(nb.index(nb.select()), 1)

                # Close & reopen
                win1.destroy()
                root.update_idletasks()
                win_reopen = frame.open_preflight_report_dialog(initial_tab="preview")
                self.assertIsNotNone(win_reopen)
                w = frame._preflight_report_widgets

                # Fresh report copy buttons enabled and copy current SHA-256 & passed status (mocked, zero clipboard touch)
                self.assertEqual(str(w["copy_all_btn"].cget("state")), "normal")
                self.assertEqual(str(w["copy_filtered_btn"].cget("state")), "normal")
                self.assertEqual(str(w["copy_selected_btn"].cget("state")), "normal")
                copy_calls.clear()
                with mock.patch.object(frame, "_copy_text_to_clipboard", side_effect=_mock_copy):
                    w["copy_all_cb"]()
                    self.assertEqual(len(copy_calls), 1)
                    self.assertIn("内容预检通过", copy_calls[0][0])
                    self.assertIn(_sha256_bytes(b"IMG_B"), copy_calls[0][0])
                    w["copy_filtered_cb"]()
                    self.assertEqual(len(copy_calls), 2)
                    self.assertIn(_sha256_bytes(b"IMG_B"), copy_calls[1][0])

                # Helper to assert stale copy protection across all 3 invalidation paths (mocked, zero clipboard touch)
                def _assert_copy_blocked(label: str) -> None:
                    self.assertEqual(str(w["copy_all_btn"].cget("state")), "disabled", msg=label)
                    self.assertEqual(str(w["copy_filtered_btn"].cget("state")), "disabled", msg=label)
                    self.assertEqual(str(w["copy_selected_btn"].cget("state")), "disabled", msg=label)
                    self.assertEqual(str(w["preview_copy_all_btn"].cget("state")), "disabled", msg=label)
                    self.assertEqual(str(w["preview_copy_detail_btn"].cget("state")), "disabled", msg=label)
                    copy_calls.clear()
                    with mock.patch.object(frame, "_copy_text_to_clipboard", side_effect=_mock_copy):
                        w["copy_all_cb"]()
                        w["copy_filtered_cb"]()
                        w["copy_selected_cb"]()
                    self.assertEqual(copy_calls, [], msg=f"{label}: stale report must not invoke copy")

                # 1) Mutating choice marks stale, clears preview tree, disables preview locate & copy buttons
                frame.item_tree.selection_set(cid_theme)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertTrue(frame._preflight_stale)
                self.assertEqual(len(w["preview_file_tree"].get_children()), 0)
                self.assertEqual(str(frame._preflight_preview_btn.cget("state")), "disabled")
                self.assertEqual(str(w["preview_locate_file_btn"].cget("state")), "disabled")
                self.assertEqual(frame.locate_preview_conflict("UI/Face/clash.png", cid_clash)["mode"], "stale")
                _assert_copy_blocked("after apply_choice")

                # 2) Undo also keeps/marks stale & blocks copy
                frame.undo_last_choice()
                self.assertTrue(frame._preflight_stale)
                _assert_copy_blocked("after undo_last_choice")

                # 3) Re-preflight -> fresh again -> cancel async keeps stale & blocks copy -> late result dropped
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertFalse(frame._preflight_stale)
                self.assertEqual(str(w["copy_all_btn"].cget("state")), "normal")
                self.assertEqual(str(w["copy_filtered_btn"].cget("state")), "normal")

                def _slow(*_a, cancel_event=None, **_kw):
                    for _ in range(40):
                        if cancel_event is not None and cancel_event.is_set():
                            raise mm.MergeCancelledError("cancelled")
                        time.sleep(0.01)
                    return frame._preflight_report

                with mock.patch("mod_merge_preflight.preflight_merge", side_effect=_slow):
                    self.assertTrue(frame.start_preflight(run_async=True, open_dialog=False))
                    self.assertTrue(frame._preflight_stale)
                    self.assertTrue(frame.cancel_preflight())
                    self.assertTrue(frame._preflight_stale)
                _assert_copy_blocked("after cancel_preflight")

                # Also verify P3-02 GUI wording on BASE/BASE (1 revert + 1 drop)
                frame._choices = {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE}
                frame._refresh_summary_and_views()
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                totals_txt = str(w["totals_lbl"].cget("text"))
                out_txt_content = w["output_text"].get("1.0", "end")
                self.assertIn("省略写出 2（恢复原版 1/放弃新增 1）", totals_txt)
                self.assertIn("省略写出文件（2 个：恢复原版 1、放弃新增 1）：", out_txt_content)
                self.assertIn("= UI/Face/clash.png [放弃新增]", out_txt_content)
                self.assertIn("= UI/Other/theme.dat [恢复原版]", out_txt_content)
                self.assertNotIn("恢复原版省略", out_txt_content)
                # Restore A/B for subsequent checks
                frame._choices = {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}
                frame._refresh_summary_and_views()
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                with mock.patch("mod_merge_preflight.preflight_merge", side_effect=_slow):
                    self.assertTrue(frame.start_preflight(run_async=True, open_dialog=False))
                    self.assertTrue(frame.cancel_preflight())

                # Late result from old generation dropped
                cur_rep = frame._preflight_report
                frame._preflight_queue.put((frame._preflight_gen - 1, "old_key", cur_rep, None))
                frame._poll_preflight_worker()
                self.assertTrue(frame._preflight_stale)

                # Non-cancel worker exception clears old passing report (never masquerades as current)
                def _boom(*_a, **_kw):
                    raise RuntimeError("injected preflight failure")

                with mock.patch("mod_merge_preflight.preflight_merge", side_effect=_boom), \
                     mock.patch.object(messagebox, "showerror", side_effect=lambda title, msg, **_kw: info_calls.append((str(title), str(msg)))):
                    self.assertTrue(frame.start_preflight(run_async=True, open_dialog=False))
                    deadline = time.monotonic() + 2.0
                    while frame.is_preflighting() and time.monotonic() < deadline:
                        root.update()
                        time.sleep(0.01)
                self.assertIsNone(frame._preflight_report)
                self.assertFalse(frame._preflight_stale)
                self.assertIsNone(frame._preflight_poll_after_id)
                self.assertEqual(str(frame._preflight_preview_btn.cget("state")), "disabled")

                # Fresh preflight -> formal export -> save plan JSON has no preview -> unsaved draft intact
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                pv_final = frame._preflight_report.final_diff_preview
                assert pv_final is not None
                out_dir = t / "gui_out"
                out_dir.mkdir()
                self.assertTrue(frame.export_merged_romfs(out_dir, run_async=False))
                _assert_preview_matches_disk(self, pv_final, out_dir)
                plan_json = t / "plan.json"
                self.assertTrue(frame.save_merge_plan(plan_json))
                raw_json = json.loads(plan_json.read_text(encoding="utf-8"))
                self.assertNotIn("final_diff_preview", raw_json)
                self.assertNotIn("preflight", raw_json)
                self.assertEqual(frame._get_unsaved_parts(), ["Person.bin (未保存草稿)"])

                # Multi-conflict same-file picker test (never guesses first)
                if _has_real_bins():
                    van_i = _make_mini_vanilla_gd(t / "van_i", ("Item.bin",))
                    ibf = gb.read_bin(van_i / "romfs/GameData/Item.bin")
                    ia, ib = copy.deepcopy(ibf), copy.deepcopy(ibf)
                    ra = {r.key: r for r in ia.table("アイテム").rows if r.key}["IID_鉄の剣"]
                    rb = {r.key: r for r in ib.table("アイテム").rows if r.key}["IID_鉄の剣"]
                    ra.values["威力"], rb.values["威力"] = int(ra.values["威力"]) + 1, int(rb.values["威力"]) + 2
                    ra.values["命中"], rb.values["命中"] = int(ra.values["命中"]) + 3, int(rb.values["命中"]) + 6
                    ma_i, mb_i = t / "ma_i", t / "mb_i"
                    _write_bin(ma_i, "Item.bin", ia)
                    _write_bin(mb_i, "Item.bin", ib)
                    plan_i = mm.analyze_merge(van_i, ma_i, mb_i)
                    cids_i = sorted(plan_i.conflicts.keys())
                    self.assertEqual(len(cids_i), 2)
                    frame.set_vanilla_dir(van_i)
                    self.assertIsNone(frame._preflight_report)
                    frame._plan = plan_i
                    frame._choices = {cids_i[0]: mm.CHOICE_A, cids_i[1]: mm.CHOICE_B}
                    frame._refresh_summary_and_views()
                    self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                    # Cancel multi-picker -> does not jump to first
                    res_cancel = frame.locate_preview_file("GameData/Item.bin", candidate_picker_cb=lambda _e, _c: None)
                    self.assertFalse(res_cancel["located"])
                    self.assertEqual(res_cancel["mode"], "cancelled_multi")
                    # Explicit pick exact conflict -> jumps to that exact conflict (not blindly first)
                    target_cid = cids_i[1]
                    res_pick = frame.locate_preview_file(
                        "GameData/Item.bin",
                        candidate_picker_cb=lambda _e, cs: target_cid if target_cid in cs else None,
                    )
                    self.assertTrue(res_pick["located"])
                    self.assertEqual(res_pick["conflict_id"], target_cid)
                    self.assertEqual(frame.item_tree.selection(), (target_cid,))

                # Switch source clears preview & closes dialog
                frame.set_mod_b(mb)
                self.assertIsNone(frame._preflight_report)
                self.assertIsNone(frame._preflight_report_win)

                frame.destroy()
                root.update_idletasks()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
