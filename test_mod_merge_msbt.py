"""test_mod_merge_msbt.py - Phase 3A automated tests for label-level MSBT merging, readback, and GUI."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import shutil
import struct
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import mod_merge as mm
import mod_merge_msbt as mmm
import mod_session_base as msb
import mod_viewer as mv
import msbt

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"
CN_DIR = ROOT / "CNzh"
JP_DIR = ROOT / "JPja"


def _has_msbt_fixtures() -> bool:
    return (
        (CN_DIR / "Job.msbt.zst").is_file()
        and (CN_DIR / "Skill.msbt.zst").is_file()
        and (CN_DIR / "Item.msbt.zst").is_file()
        and (JP_DIR / "Job.msbt.zst").is_file()
        and (VAN_GD / "Job.bin").is_file()
        and (VAN_GD / "Skill.bin").is_file()
        and (VAN_GD / "Item.bin").is_file()
        and (VAN_GD / "Person.bin").is_file()
    )


def _snapshot_dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_custom_vanilla(
    base_dir: Path,
    *,
    seed_bins: tuple[str, ...] = ("Job.bin", "Skill.bin", "Item.bin", "Person.bin"),
    seed_cn: tuple[str, ...] = ("Job.msbt.zst", "Skill.msbt.zst", "Item.msbt.zst"),
    seed_jp: tuple[str, ...] = ("Job.msbt.zst",),
) -> Path:
    gd = base_dir / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for fn in seed_bins:
        src = VAN_GD / fn
        if src.is_file():
            shutil.copy2(src, gd / fn)
    for lang, src_dir, names in (("CNzh", CN_DIR, seed_cn), ("JPja", JP_DIR, seed_jp)):
        dst_dir = base_dir / "Msg" / lang
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fn in names:
            src = src_dir / fn
            if src.is_file():
                shutil.copy2(src, dst_dir / fn)
    return base_dir


def _write_bytes(root: Path, rel: str, data: bytes) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


def _set_raw_blob_on_doc(doc: msbt.MsbtDocument, label: str, blob: bytes) -> None:
    doc._set_blob(label, blob)


def _build_synthetic_msbt(
    labels_and_blobs: list[tuple[str, bytes]],
    *,
    num_buckets: int = 7,
    utf16: bool = False,
    duplicate_label: tuple[str, int] | None = None,
    extra_unlabeled: list[bytes] | None = None,
    aliases: list[tuple[str, int]] | None = None,
    include_aux: bool = False,
    atr_strings_per_entry: list[bytes] | None = None,
    tsy_per_entry: list[int] | None = None,
    aocm_per_entry: list[int] | None = None,
    omit_ato1_with_atr_tail: bool = False,
    custom_ato1_bytes: bytes | None = None,
    unknown_section: tuple[str, bytes] | None = None,
    out_of_range_label: tuple[str, int] | None = None,
    wrong_bucket_label: tuple[str, int] | None = None,
    level: int = 19,
    write_checksum: bool = False,
) -> bytes:
    """Build a synthetic `.msbt.zst` fixture for testing edge structures and blockers."""
    txt_entries: list[bytes] = []
    lbl_pairs: list[tuple[str, int]] = []
    for name, blob in labels_and_blobs:
        idx = len(txt_entries)
        txt_entries.append(blob)
        lbl_pairs.append((name, idx))
    if extra_unlabeled:
        txt_entries.extend(extra_unlabeled)
    if aliases:
        lbl_pairs.extend(aliases)
    if duplicate_label is not None:
        lbl_pairs.append(duplicate_label)
    if out_of_range_label is not None:
        lbl_pairs.append(out_of_range_label)

    # LBL1
    buckets: list[list[tuple[str, int]]] = [[] for _ in range(num_buckets)]
    for name, idx in lbl_pairs:
        buckets[msbt._lbl1_hash(name, num_buckets)].append((name, idx))
    if wrong_bucket_label is not None:
        wname, widx = wrong_bucket_label
        wrong_b = (msbt._lbl1_hash(wname, num_buckets) + 1) % num_buckets
        buckets[wrong_b].append((wname, widx))
    lbl_hdr = bytearray(4 + 8 * num_buckets)
    struct.pack_into("<I", lbl_hdr, 0, num_buckets)
    lbl_body = bytearray()
    for k, ents in enumerate(buckets):
        struct.pack_into("<II", lbl_hdr, 4 + 8 * k, len(ents), len(lbl_hdr) + len(lbl_body))
        for name, idx in ents:
            enc = name.encode("ascii")
            lbl_body.append(len(enc))
            lbl_body.extend(enc)
            lbl_body.extend(struct.pack("<I", idx))
    lbl_bytes = bytes(lbl_hdr) + bytes(lbl_body)

    # TXT2
    n_txt = len(txt_entries)
    txt_hdr = bytearray(4 + 4 * n_txt)
    struct.pack_into("<I", txt_hdr, 0, n_txt)
    txt_body = bytearray()
    for k, blob in enumerate(txt_entries):
        struct.pack_into("<I", txt_hdr, 4 + 4 * k, len(txt_hdr) + len(txt_body))
        txt_body.extend(blob)
    txt_bytes = bytes(txt_hdr) + bytes(txt_body)

    sections: list[tuple[str, bytes]] = [("LBL1", lbl_bytes)]

    if include_aux:
        attr_sz = 5
        ato_bytes = custom_ato1_bytes if custom_ato1_bytes is not None else struct.pack("<II", 0, 4)
        if not omit_ato1_with_atr_tail:
            sections.append(("ATO1", ato_bytes))
        table_end = 8 + n_txt * attr_sz
        tail = bytearray()
        recs = bytearray()
        for i in range(n_txt):
            s_val = (
                atr_strings_per_entry[i]
                if (atr_strings_per_entry is not None and i < len(atr_strings_per_entry))
                else (b"\x00\x00" if utf16 else b"\x00")
            )
            ptr = table_end + len(tail)
            tail.extend(s_val)
            recs.extend(struct.pack("<IB", ptr, (i + 1) & 0xFF))
        atr_bytes = struct.pack("<II", n_txt, attr_sz) + bytes(recs) + bytes(tail)
        sections.append(("ATR1", atr_bytes))

        tsy_buf = bytearray()
        for i in range(n_txt):
            sv = tsy_per_entry[i] if (tsy_per_entry is not None and i < len(tsy_per_entry)) else 0
            tsy_buf.extend(struct.pack("<I", sv))
        sections.append(("TSY1", bytes(tsy_buf)))

    sections.append(("TXT2", txt_bytes))

    if include_aux and aocm_per_entry is not None:
        aocm_buf = bytearray(struct.pack("<H", n_txt))
        for i in range(n_txt):
            aocm_buf.append((aocm_per_entry[i] if i < len(aocm_per_entry) else 0xFF) & 0xFF)
        sections.append(("AOCM", bytes(aocm_buf)))

    if unknown_section is not None:
        sections.append(unknown_section)

    body = bytearray()
    for tag, sb in sections:
        body.extend(tag.encode("ascii"))
        body.extend(struct.pack("<I", len(sb)))
        body.extend(b"\x00" * 8)
        body.extend(sb)
        rem = len(sb) & 15
        if rem:
            body.extend(b"\xab" * (16 - rem))

    hdr = bytearray(32)
    hdr[0:8] = b"MsgStdBn"
    hdr[8:10] = b"\xff\xfe"
    hdr[12] = 1 if utf16 else 0
    hdr[13] = 3
    struct.pack_into("<H", hdr, 14, len(sections))
    struct.pack_into("<I", hdr, 18, 32 + len(body))
    raw_msbt = bytes(hdr) + bytes(body)
    if write_checksum:
        import zstandard
        return zstandard.ZstdCompressor(level=level, write_checksum=True).compress(raw_msbt)
    return msb.compress_msbt_bytes(raw_msbt, level=level)


class MsbtMergeEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_msbt_fixtures():
            self.skipTest("Local vanilla CNzh/JPja MSBT or GameData fixtures missing")

    def test_01_section1_acceptance_example_with_bin_assets_swap_and_digest_immutability(self) -> None:
        """Section 1 example end-to-end via analyze_merge/export_merge with Job.bin & assets, A/B swap, and readback."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla")
            rel = "Msg/CNzh/Job.msbt.zst"
            van_msbt_path = van_dir / rel
            van_doc = msbt.load_doc_bytes(van_msbt_path.read_bytes(), compressed=True)

            # Pick 3 real labels in CNzh/Job.msbt.zst and seed exact Section 1 baseline texts
            name_labels = sorted(lbl for lbl in van_doc.labels if not lbl.startswith("MJID_H_"))
            help_labels = sorted(lbl for lbl in van_doc.labels if lbl.startswith("MJID_H_"))
            lbl_n1, lbl_n2, lbl_h1 = name_labels[0], name_labels[1], help_labels[0]
            lbl_untouched = name_labels[2]
            untouched_orig_blob = van_doc.txt_entries[van_doc.labels[lbl_untouched]]

            _set_raw_blob_on_doc(van_doc, lbl_n1, "剑士".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(van_doc, lbl_n2, "骑士".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(van_doc, lbl_h1, "移动力 +1".encode("utf-8") + b"\x00")
            van_msbt_path.write_bytes(msb.compress_msbt_doc(van_doc, level=19))

            # Prepare Mod A and Mod B with MSBT edits + Job.bin edits + regular assets
            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            doc_a = copy.deepcopy(van_doc)
            _set_raw_blob_on_doc(doc_a, lbl_n1, "剑客".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(doc_a, lbl_h1, "移动力 +2".encode("utf-8") + b"\x00")
            _write_bytes(mod_a, rel, msb.compress_msbt_doc(doc_a, level=19))

            doc_b = copy.deepcopy(van_doc)
            _set_raw_blob_on_doc(doc_b, lbl_n2, "铁骑".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(doc_b, lbl_h1, "移动力 +3".encode("utf-8") + b"\x00")
            _write_bytes(mod_b, rel, msb.compress_msbt_doc(doc_b, level=19))

            # Coexisting Job.bin non-conflicting edits + regular assets
            van_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            jid = next(r.key for r in van_job.table("兵種").rows if r.key)
            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            base_str = int(next(r for r in van_job.table("兵種").rows if r.key == jid).values["力"])
            base_spd = int(next(r for r in van_job.table("兵種").rows if r.key == jid).values["速さ"])
            next(r for r in ja.table("兵種").rows if r.key == jid).values["力"] = base_str + 3
            next(r for r in jb.table("兵種").rows if r.key == jid).values["速さ"] = base_spd + 4
            _write_bytes(mod_a, "GameData/Job.bin", gb.write_bin(ja))
            _write_bytes(mod_b, "GameData/Job.bin", gb.write_bin(jb))
            _write_bytes(mod_a, "UI/Face/msbt_a.png", b"IMG_A")
            _write_bytes(mod_b, "UI/Face/msbt_b.png", b"IMG_B")

            dig_v_before = _snapshot_dir_digests(van_dir)
            dig_a_before = _snapshot_dir_digests(t / "mod_a")
            dig_b_before = _snapshot_dir_digests(t / "mod_b")

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.blocker_count, 0)
            fp_msg = plan.files[rel]
            self.assertEqual(fp_msg.category, "msbt")
            self.assertEqual(fp_msg.strategy, "merge_msbt")
            self.assertEqual(fp_msg.auto_count, 2)
            self.assertEqual(fp_msg.conflict_count, 1)

            cid_h1 = mm.make_conflict_id(rel, "MSBT", "", lbl_h1, "text")
            self.assertIn(cid_h1, plan.conflicts)
            self.assertEqual(plan.conflicts[cid_h1].table, "MSBT")
            self.assertEqual(plan.conflicts[cid_h1].group, "CNzh")
            self.assertEqual(plan.conflicts[cid_h1].row_display, lbl_h1)
            self.assertEqual(plan.conflicts[cid_h1].base_val, "移动力 +1")
            self.assertEqual(plan.conflicts[cid_h1].a_val, "移动力 +2")
            self.assertEqual(plan.conflicts[cid_h1].b_val, "移动力 +3")

            # Export 1: resolve help conflict with B -> 剑客 / 铁骑 / 移动力 +3
            out1 = t / "out_b"
            out1.mkdir()
            res1 = mm.export_merge(plan, {cid_h1: mm.CHOICE_B}, out1)
            self.assertIn(rel, res1["rel_paths"])
            self.assertIn("GameData/Job.bin", res1["rel_paths"])
            rb1 = msbt.load_doc_bytes((out1 / "romfs" / rel).read_bytes(), compressed=True)
            self.assertEqual(rb1.txt_entries[rb1.labels[lbl_n1]], "剑客".encode("utf-8") + b"\x00")
            self.assertEqual(rb1.txt_entries[rb1.labels[lbl_n2]], "铁骑".encode("utf-8") + b"\x00")
            self.assertEqual(rb1.txt_entries[rb1.labels[lbl_h1]], "移动力 +3".encode("utf-8") + b"\x00")
            self.assertEqual(rb1.txt_entries[rb1.labels[lbl_untouched]], untouched_orig_blob)
            rb1_job = gb.read_bin(out1 / "romfs" / "GameData" / "Job.bin")
            r1 = next(r for r in rb1_job.table("兵種").rows if r.key == jid)
            self.assertEqual((r1.values["力"], r1.values["速さ"]), (base_str + 3, base_spd + 4))
            self.assertEqual((out1 / "romfs" / "UI/Face/msbt_a.png").read_bytes(), b"IMG_A")
            self.assertEqual((out1 / "romfs" / "UI/Face/msbt_b.png").read_bytes(), b"IMG_B")

            # Export 2: change help conflict to BASE -> only help reverts to 移动力 +1; both renames preserved!
            out2 = t / "out_base"
            out2.mkdir()
            mm.export_merge(plan, {cid_h1: mm.CHOICE_BASE}, out2)
            rb2 = msbt.load_doc_bytes((out2 / "romfs" / rel).read_bytes(), compressed=True)
            self.assertEqual(rb2.txt_entries[rb2.labels[lbl_n1]], "剑客".encode("utf-8") + b"\x00")
            self.assertEqual(rb2.txt_entries[rb2.labels[lbl_n2]], "铁骑".encode("utf-8") + b"\x00")
            self.assertEqual(rb2.txt_entries[rb2.labels[lbl_h1]], "移动力 +1".encode("utf-8") + b"\x00")

            # Swap A and B -> auto-merged label results must be identical
            plan_sw = mm.analyze_merge(van_dir, t / "mod_b", t / "mod_a")
            auto_ab = {it.row_key: it.auto_result for it in plan.files[rel].items if it.kind == "auto"}
            auto_ba = {it.row_key: it.auto_result for it in plan_sw.files[rel].items if it.kind == "auto"}
            self.assertEqual(auto_ab, auto_ba)

            # Vanilla, Mod A, and Mod B disk digests completely untouched
            self.assertEqual(_snapshot_dir_digests(van_dir), dig_v_before)
            self.assertEqual(_snapshot_dir_digests(t / "mod_a"), dig_a_before)
            self.assertEqual(_snapshot_dir_digests(t / "mod_b"), dig_b_before)

    def test_02_lifecycle_cases_missing_new_delete_empty_revert_and_all_deleted(self) -> None:
        """Cover missing file, 1-side/2-side new file, dedup, diff-add, deletes, del-vs-mod, empty vs absent, omissions."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", seed_cn=("Job.msbt.zst",), seed_jp=())

            # Seed synthetic vanilla files for full lifecycle testing
            rel_life = "Msg/CNzh/Lifecycle.msbt.zst"
            rel_only_a_edit = "Msg/CNzh/SingleSide.msbt.zst"
            rel_revert = "Msg/CNzh/RevertToBase.msbt.zst"
            rel_all_del = "Msg/CNzh/AllDeleted.msbt.zst"
            rel_new_1 = "Msg/CNzh/NewOneSide.msbt.zst"
            rel_new_2 = "Msg/CNzh/NewBothSides.msbt.zst"
            rel_new_drop_all = "Msg/CNzh/NewDropAll.msbt.zst"

            van_life = _build_synthetic_msbt([
                ("L_DEL_A", b"OrigA\x00"),
                ("L_DEL_BOTH", b"OrigBoth\x00"),
                ("L_DEL_VS_MOD", b"OrigDM\x00"),
                ("L_TO_EMPTY", b"NotEmpty\x00"),
                ("L_EMPTY_VAN", b"\x00"),
                ("L_SAME_MOD", b"OrigSame\x00"),
            ])
            _write_bytes(van_dir, rel_life, van_life)
            _write_bytes(van_dir, rel_only_a_edit, _build_synthetic_msbt([("L1", b"Base1\x00")]))
            _write_bytes(van_dir, rel_revert, _build_synthetic_msbt([("LR", b"BaseR\x00")]))
            van_all_del = _build_synthetic_msbt([("LD1", b"One\x00"), ("LD2", b"Two\x00")], include_aux=True, aocm_per_entry=[255, 254])
            _write_bytes(van_dir, rel_all_del, van_all_del)

            mod_a = t / "a" / "romfs"
            mod_b = t / "b" / "romfs"

            # Lifecycle file
            _write_bytes(
                mod_a,
                rel_life,
                _build_synthetic_msbt([
                    ("L_DEL_VS_MOD", b"ModA\x00"),
                    ("L_TO_EMPTY", b"\x00"),
                    ("L_EMPTY_VAN", b"\x00"),
                    ("L_SAME_MOD", b"SameChanged\x00"),
                    ("L_ADD_SAME", b"AddedBoth\x00"),
                ]),
            )
            _write_bytes(
                mod_b,
                rel_life,
                _build_synthetic_msbt([
                    ("L_DEL_A", b"OrigA\x00"),
                    ("L_TO_EMPTY", b"NotEmpty\x00"),
                    ("L_EMPTY_VAN", b"\x00"),
                    ("L_SAME_MOD", b"SameChanged\x00"),
                    ("L_ADD_SAME", b"AddedBoth\x00"),
                ]),
            )

            # Single-side file (B does not provide file -> inherits vanilla)
            _write_bytes(mod_a, rel_only_a_edit, _build_synthetic_msbt([("L1", b"ChangedA\x00")]))

            # Revert-to-vanilla file (conflict resolved with BASE -> omitted)
            _write_bytes(mod_a, rel_revert, _build_synthetic_msbt([("LR", b"ModA\x00")]))
            _write_bytes(mod_b, rel_revert, _build_synthetic_msbt([("LR", b"ModB\x00")]))

            # All-deleted vanilla file (A deletes LD1, B deletes LD2 -> MUST emit valid 0-label MSBT!)
            da_del = msbt.load_doc_bytes(van_all_del, compressed=True)
            da_del.remove_label("LD1")
            db_del = msbt.load_doc_bytes(van_all_del, compressed=True)
            db_del.remove_label("LD2")
            _write_bytes(mod_a, rel_all_del, msb.compress_msbt_doc(da_del))
            _write_bytes(mod_b, rel_all_del, msb.compress_msbt_doc(db_del))

            # Brand-new file on one side only
            _write_bytes(mod_b, rel_new_1, _build_synthetic_msbt([("NEW_B1", b"OnlyBNew\x00")]))

            # Brand-new file on both sides (unique + same + conflicting add)
            _write_bytes(
                mod_a,
                rel_new_2,
                _build_synthetic_msbt([("NA", b"A\x00"), ("NS", b"Same\x00"), ("NC", b"CA\x00")], include_aux=True),
            )
            _write_bytes(
                mod_b,
                rel_new_2,
                _build_synthetic_msbt([("NB", b"B\x00"), ("NS", b"Same\x00"), ("NC", b"CB\x00")], include_aux=True),
            )

            # Brand-new file on both sides with ONLY a conflicting add -> BASE drops all -> omitted!
            _write_bytes(mod_a, rel_new_drop_all, _build_synthetic_msbt([("ND", b"DA\x00")]))
            _write_bytes(mod_b, rel_new_drop_all, _build_synthetic_msbt([("ND", b"DB\x00")]))

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)

            life_items = {it.row_key: it for it in plan.files[rel_life].items}
            self.assertNotIn("L_EMPTY_VAN", life_items)
            self.assertEqual(life_items["L_DEL_A"].auto_result, mmm.MSBT_DELETED_DISPLAY)
            self.assertEqual(life_items["L_DEL_BOTH"].auto_result, mmm.MSBT_DELETED_DISPLAY)
            self.assertEqual(life_items["L_TO_EMPTY"].a_val, mmm.MSBT_EMPTY_DISPLAY)
            self.assertEqual(life_items["L_DEL_VS_MOD"].b_val, mmm.MSBT_DELETED_DISPLAY)
            self.assertEqual(life_items["L_SAME_MOD"].status, "auto_same")
            self.assertEqual(life_items["L_ADD_SAME"].status, "msbt_add_same")

            cid_dm = mm.make_conflict_id(rel_life, "MSBT", "", "L_DEL_VS_MOD", "text")
            cid_rev = mm.make_conflict_id(rel_revert, "MSBT", "", "LR", "text")
            cid_nc = mm.make_conflict_id(rel_new_2, "MSBT", "", "NC", "text")
            cid_nd = mm.make_conflict_id(rel_new_drop_all, "MSBT", "", "ND", "text")
            self.assertEqual(plan.conflicts[cid_nc].base_val, mmm.MSBT_ABSENT_DISPLAY)

            out = t / "out_life"
            out.mkdir()
            res = mm.export_merge(
                plan,
                {
                    cid_dm: mm.CHOICE_B,       # delete L_DEL_VS_MOD
                    cid_rev: mm.CHOICE_BASE,   # revert rel_revert to vanilla -> omit!
                    cid_nc: mm.CHOICE_BASE,    # drop conflicting added label NC, keep NA/NB/NS
                    cid_nd: mm.CHOICE_BASE,    # drop only added label ND -> omit rel_new_drop_all!
                },
                out,
            )
            out_romfs = out / "romfs"
            self.assertIn(rel_revert, res["reverted_paths"])
            self.assertIn(rel_new_drop_all, res["reverted_paths"])
            self.assertFalse((out_romfs / rel_revert).exists())
            self.assertFalse((out_romfs / rel_new_drop_all).exists())

            # All-deleted vanilla file MUST exist on disk with 0 labels!
            self.assertTrue((out_romfs / rel_all_del).is_file())
            rb_all_del = msbt.load_doc_bytes((out_romfs / rel_all_del).read_bytes(), compressed=True)
            self.assertEqual(rb_all_del.labels, {})

            # Lifecycle file readback
            rb_life = msbt.load_doc_bytes((out_romfs / rel_life).read_bytes(), compressed=True)
            self.assertEqual(set(rb_life.labels), {"L_TO_EMPTY", "L_EMPTY_VAN", "L_SAME_MOD", "L_ADD_SAME"})
            self.assertEqual(rb_life.txt_entries[rb_life.labels["L_TO_EMPTY"]], b"\x00")
            self.assertEqual(rb_life.txt_entries[rb_life.labels["L_EMPTY_VAN"]], b"\x00")

            # New files readback
            rb_n1 = msbt.load_doc_bytes((out_romfs / rel_new_1).read_bytes(), compressed=True)
            self.assertEqual(rb_n1.txt_entries[rb_n1.labels["NEW_B1"]], b"OnlyBNew\x00")
            rb_n2 = msbt.load_doc_bytes((out_romfs / rel_new_2).read_bytes(), compressed=True)
            self.assertEqual(set(rb_n2.labels), {"NA", "NB", "NS"})

    def test_03_compression_args_literal_braces_control_codes_and_tilde_preservation(self) -> None:
        """Different Zstd levels cause no conflict; args, literal {0}, repeated args, multiline, tilde, ctrl codes exact."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", seed_cn=("Skill.msbt.zst", "Job.msbt.zst"), seed_jp=())
            rel_sk = "Msg/CNzh/Skill.msbt.zst"
            rel_job = "Msg/CNzh/Job.msbt.zst"
            van_sk = msbt.load_doc_bytes((van_dir / rel_sk).read_bytes(), compressed=True)
            van_job = msbt.load_doc_bytes((van_dir / rel_job).read_bytes(), compressed=True)

            mod_a = t / "a" / "romfs"
            mod_b = t / "b" / "romfs"

            # Job.msbt.zst identical content at different compression levels -> completely skipped (unchanged)
            _write_bytes(mod_a, rel_job, msb.compress_msbt_doc(van_job, level=1))
            _write_bytes(mod_b, rel_job, msb.compress_msbt_doc(van_job, level=19))

            lbls = sorted(van_sk.labels)
            l_mix, l_ctrl, l_untouched = lbls[0], lbls[1], lbls[2]
            untouched_orig = van_sk.txt_entries[van_sk.labels[l_untouched]]

            arg0 = b"\x0e\x01\x00\x00\x00\x00\x00"
            arg1 = b"\x0e\x01\x00\x01\x00\x00\x00"
            unk_ctrl = b"\x0e\x07\x00\x04\x00\x01\x00\x00"
            complex_blob_a = (
                "字面{0}与真实".encode("utf-8") + arg0
                + "再重复".encode("utf-8") + arg0
                + "\n第二行\ue201～全角ＡＢＣ".encode("utf-8") + arg1 + unk_ctrl + b"\x00"
            )
            color4 = b"\x0e\x00\x00\x03\x00\x02\x00\x04\x00"
            color5 = b"\x0e\x00\x00\x03\x00\x02\x00\x05\x00"
            color_rst = b"\x0e\x00\x00\x03\x00\x02\x00\xff\x00"
            ctrl_blob_a = color4 + "强化效果".encode("utf-8") + color_rst + b"\x00"
            ctrl_blob_b = color5 + "强化效果".encode("utf-8") + color_rst + b"\x00"

            da = copy.deepcopy(van_sk)
            _set_raw_blob_on_doc(da, l_mix, complex_blob_a)
            _set_raw_blob_on_doc(da, l_ctrl, ctrl_blob_a)
            db = copy.deepcopy(van_sk)
            _set_raw_blob_on_doc(db, l_ctrl, ctrl_blob_b)
            _write_bytes(mod_a, rel_sk, msb.compress_msbt_doc(da, level=3))
            _write_bytes(mod_b, rel_sk, msb.compress_msbt_doc(db, level=15))

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            self.assertIn(rel_job, plan.unchanged_files)
            self.assertNotIn(rel_job, plan.files)
            self.assertEqual(plan.blocker_count, 0)

            items = {it.row_key: it for it in plan.files[rel_sk].items}
            self.assertEqual(items[l_mix].kind, "auto")
            self.assertIn("字面{0}", items[l_mix].a_val)
            self.assertIn("⟦参数:0⟧", items[l_mix].a_val)
            self.assertIn("⟦参数:1⟧", items[l_mix].a_val)
            self.assertIn("⟦控制:g7:t4:00⟧", items[l_mix].a_val)
            self.assertIn("～⟦U+E201⟧", items[l_mix].a_val)

            cid_ctrl = mm.make_conflict_id(rel_sk, "MSBT", "", l_ctrl, "text")
            self.assertIn(cid_ctrl, plan.conflicts)
            self.assertIn("⟦颜色:4⟧", plan.conflicts[cid_ctrl].a_val)
            self.assertIn("⟦颜色:5⟧", plan.conflicts[cid_ctrl].b_val)

            out = t / "out_ctrl"
            out.mkdir()
            mm.export_merge(plan, {cid_ctrl: mm.CHOICE_B}, out)
            rb = msbt.load_doc_bytes((out / "romfs" / rel_sk).read_bytes(), compressed=True)
            self.assertEqual(rb.txt_entries[rb.labels[l_mix]], complex_blob_a)
            self.assertEqual(rb.txt_entries[rb.labels[l_ctrl]], ctrl_blob_b)
            self.assertEqual(rb.txt_entries[rb.labels[l_untouched]], untouched_orig)

    def test_04_cross_file_cross_lang_aux_alias_blockers_and_readback_abort(self) -> None:
        """Same label across files & languages resolves independently; aux, aliases, blockers, and readback-failure abort."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", seed_cn=("Job.msbt.zst",), seed_jp=("Job.msbt.zst",))
            rel_cn = "Msg/CNzh/Job.msbt.zst"
            rel_jp = "Msg/JPja/Job.msbt.zst"
            rel_cn2 = "Msg/CNzh/JobExtra.msbt.zst"

            cn_doc = msbt.load_doc_bytes((van_dir / rel_cn).read_bytes(), compressed=True)
            jp_doc = msbt.load_doc_bytes((van_dir / rel_jp).read_bytes(), compressed=True)
            shared_lbl = sorted(set(cn_doc.labels) & set(jp_doc.labels))[0]
            _write_bytes(van_dir, rel_cn2, _build_synthetic_msbt([(shared_lbl, b"ExtraBase\x00")]))

            mod_a = t / "a" / "romfs"
            mod_b = t / "b" / "romfs"

            cna, cnb = copy.deepcopy(cn_doc), copy.deepcopy(cn_doc)
            _set_raw_blob_on_doc(cna, shared_lbl, "中文A".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(cnb, shared_lbl, "中文B".encode("utf-8") + b"\x00")
            _write_bytes(mod_a, rel_cn, msb.compress_msbt_doc(cna))
            _write_bytes(mod_b, rel_cn, msb.compress_msbt_doc(cnb))

            jpa, jpb = copy.deepcopy(jp_doc), copy.deepcopy(jp_doc)
            _set_raw_blob_on_doc(jpa, shared_lbl, "日本語A".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(jpb, shared_lbl, "日本語B".encode("utf-8") + b"\x00")
            _write_bytes(mod_a, rel_jp, msb.compress_msbt_doc(jpa))
            _write_bytes(mod_b, rel_jp, msb.compress_msbt_doc(jpb))

            _write_bytes(mod_a, rel_cn2, _build_synthetic_msbt([(shared_lbl, b"ExtraA\x00")]))
            _write_bytes(mod_b, rel_cn2, _build_synthetic_msbt([(shared_lbl, b"ExtraB\x00")]))

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            cid_cn = mm.make_conflict_id(rel_cn, "MSBT", "", shared_lbl, "text")
            cid_jp = mm.make_conflict_id(rel_jp, "MSBT", "", shared_lbl, "text")
            cid_cn2 = mm.make_conflict_id(rel_cn2, "MSBT", "", shared_lbl, "text")
            self.assertEqual(len({cid_cn, cid_jp, cid_cn2}), 3)

            # Choose A for CNzh/Job, B for JPja/Job, BASE for CNzh/JobExtra (omitted!)
            out = t / "out_iso"
            out.mkdir()
            res = mm.export_merge(plan, {cid_cn: mm.CHOICE_A, cid_jp: mm.CHOICE_B, cid_cn2: mm.CHOICE_BASE}, out)
            self.assertIn(rel_cn2, res["reverted_paths"])
            self.assertFalse((out / "romfs" / rel_cn2).exists())
            self.assertEqual(
                msbt.load_doc_bytes((out / "romfs" / rel_cn).read_bytes(), compressed=True).txt_entries[
                    msbt.load_doc_bytes((out / "romfs" / rel_cn).read_bytes(), compressed=True).labels[shared_lbl]
                ],
                "中文A".encode("utf-8") + b"\x00",
            )
            rb_jp = msbt.load_doc_bytes((out / "romfs" / rel_jp).read_bytes(), compressed=True)
            self.assertEqual(rb_jp.txt_entries[rb_jp.labels[shared_lbl]], "日本語B".encode("utf-8") + b"\x00")

            # Simulated readback mismatch: tamper built zst_bytes (altering an untouched label) -> MUST abort & deliver nothing!
            orig_build = mmm.build_merged_msbt

            def _tampered_build(rel_p, vb, ab, bb, ch):
                r = orig_build(rel_p, vb, ab, bb, ch)
                if rel_p == rel_cn and not r.omitted and r.zst_bytes is not None:
                    tampered_doc = msbt.load_doc_bytes(r.zst_bytes, compressed=True)
                    other_lbl = next(k for k in tampered_doc.labels if k != shared_lbl)
                    _set_raw_blob_on_doc(tampered_doc, other_lbl, b"SILENT_CORRUPTION\x00")
                    r.zst_bytes = msb.compress_msbt_doc(tampered_doc)
                return r

            out_bad = t / "out_readback_fail"
            out_bad.mkdir()
            with mock.patch("mod_merge_msbt.build_merged_msbt", side_effect=_tampered_build):
                with self.assertRaises(mm.MergeValidationError) as ctx:
                    mm.export_merge(plan, {cid_cn: mm.CHOICE_A, cid_jp: mm.CHOICE_B, cid_cn2: mm.CHOICE_BASE}, out_bad)
            self.assertIn("回读核对失败", str(ctx.exception))
            self.assertEqual(list(out_bad.iterdir()), [])  # nothing delivered!

        # Aux preservation, shared-index alias safety, unlabeled preservation, and structural blockers
        rel = "Msg/CNzh/Synth.msbt.zst"
        van = _build_synthetic_msbt(
            [("L_SH1", b"SharedOrig\x00"), ("L_BASE2", b"Base2\x00")],
            extra_unlabeled=[b"UnlabeledKeep\x00"],
            aliases=[("L_SH2", 0)],
            include_aux=True,
            atr_strings_per_entry=[b"Spk0\x00", b"Spk1\x00", b"SpkUnlab\x00"],
            tsy_per_entry=[10, 20, 30],
            aocm_per_entry=[250, 251, 252],
        )
        base_ma = _build_synthetic_msbt(
            [("L_SH2", b"SharedOrig\x00"), ("L_BASE2", b"Base2\x00")],
            extra_unlabeled=[b"UnlabeledKeep\x00"],
            include_aux=True,
            atr_strings_per_entry=[b"Spk0\x00", b"Spk1\x00", b"SpkUnlab\x00"],
            tsy_per_entry=[10, 20, 30],
            aocm_per_entry=[250, 251, 252],
        )
        da_parsed = mmm.parse_msbt_strict(base_ma, rel_path=rel, side_label="Mod A")
        da_doc = copy.deepcopy(da_parsed.doc)
        da_aux = list(da_parsed.aux_entries)
        da_doc.txt_entries.append(b"OnlySH1Changed\x00")
        da_aux.append(da_parsed.aux_entries[0])
        da_doc.labels["L_SH1"] = 3
        da_doc.txt_entries.append(b"NewA\x00")
        da_aux.append(mmm.AuxEntry(atr_fixed=b"\x00\x00\x00\x00\x42", atr_strings=(b"SpkCustomA\x00",), tsy=struct.pack("<I", 77), aocm=199))
        da_doc.labels["L_NEW_A"] = 4
        mmm._rebuild_aux_sections(da_doc, da_parsed, da_aux)
        mod_a_zst = msb.compress_msbt_doc(da_doc)

        db_parsed = mmm.parse_msbt_strict(van, rel_path=rel, side_label="Mod B")
        db_doc = copy.deepcopy(db_parsed.doc)
        db_aux = list(db_parsed.aux_entries)
        db_doc.txt_entries[1] = b"Base2ModB\x00"
        db_doc.txt_entries.append(b"NewB\x00")
        db_aux.append(mmm.AuxEntry(atr_fixed=b"\x00\x00\x00\x00\x55", atr_strings=(b"SpkCustomB\x00",), tsy=struct.pack("<I", 88), aocm=188))
        db_doc.labels["L_NEW_B"] = 3
        mmm._rebuild_aux_sections(db_doc, db_parsed, db_aux)
        mod_b_zst = msb.compress_msbt_doc(db_doc)

        res_synth = mmm.build_merged_msbt(rel, van, mod_a_zst, mod_b_zst, {})
        assert res_synth.zst_bytes is not None
        with tempfile.TemporaryDirectory() as tmp2:
            p = Path(tmp2) / "synth.msbt.zst"
            p.write_bytes(res_synth.zst_bytes)
            mmm.verify_msbt_readback(rel, p, res_synth)
            rb = mmm.parse_msbt_strict(p.read_bytes(), rel_path=rel, side_label="RB")
            self.assertEqual(rb.blob("L_SH1"), b"OnlySH1Changed\x00")
            self.assertEqual(rb.blob("L_SH2"), b"SharedOrig\x00")
            self.assertNotEqual(rb.label_to_idx["L_SH1"], rb.label_to_idx["L_SH2"])
            self.assertEqual(rb.doc.txt_entries[2], b"UnlabeledKeep\x00")
            self.assertEqual(rb.aux_entries[2].atr_strings, (b"SpkUnlab\x00",))
            self.assertEqual(rb.aux("L_NEW_A").atr_strings, (b"SpkCustomA\x00",))
            self.assertEqual(rb.aux("L_NEW_A").tsy, struct.pack("<I", 77))
            self.assertEqual(rb.aux("L_NEW_A").aocm, 199)
            self.assertEqual(rb.aux("L_NEW_B").atr_strings, (b"SpkCustomB\x00",))
            self.assertEqual(rb.aux("L_NEW_B").tsy, struct.pack("<I", 88))
            self.assertEqual(rb.aux("L_NEW_B").aocm, 188)

        # Structural blockers: corrupt, dup label, out-of-range index, encoding, section, aux conflict, ATR1 without ATO1
        self.assertEqual(mmm.analyze_msbt_merge(rel, van, b"NOT_ZSTD", None).strategy, "blocked")

        dup_a = _build_synthetic_msbt([("DUP_KEY", b"First\x00")], duplicate_label=("DUP_KEY", 0))
        ana_dup = mmm.analyze_msbt_merge(rel, None, dup_a, None)
        self.assertEqual(ana_dup.strategy, "blocked")
        self.assertIn("DUP_KEY", ana_dup.records[0].reason)

        oor_a = _build_synthetic_msbt([("OK", b"Ok\x00")], out_of_range_label=("BAD_IDX", 99))
        ana_oor = mmm.analyze_msbt_merge(rel, None, oor_a, None)
        self.assertEqual(ana_oor.strategy, "blocked")
        self.assertIn("BAD_IDX", ana_oor.records[0].reason)

        utf8_doc = _build_synthetic_msbt([("L1", b"A\x00")], utf16=False)
        utf16_doc = _build_synthetic_msbt([("L1", "A".encode("utf-16-le") + b"\x00\x00")], utf16=True)
        self.assertEqual(mmm.analyze_msbt_merge(rel, utf8_doc, utf16_doc, None).strategy, "blocked")

        no_aocm = _build_synthetic_msbt([("L1", b"A\x00")], include_aux=True, aocm_per_entry=None)
        with_aocm = _build_synthetic_msbt([("L1", b"B\x00")], include_aux=True, aocm_per_entry=[255])
        self.assertEqual(mmm.analyze_msbt_merge(rel, no_aocm, with_aocm, None).strategy, "blocked")

        van_aux = _build_synthetic_msbt([("L1", b"Same\x00")], include_aux=True, tsy_per_entry=[1])
        a_aux = _build_synthetic_msbt([("L1", b"Same\x00")], include_aux=True, tsy_per_entry=[2])
        b_aux = _build_synthetic_msbt([("L1", b"Same\x00")], include_aux=True, tsy_per_entry=[3])
        ana_aux_c = mmm.analyze_msbt_merge(rel, van_aux, a_aux, b_aux)
        self.assertEqual(ana_aux_c.strategy, "blocked")
        self.assertTrue(any("L1" in r.reason and "TSY1" in r.reason for r in ana_aux_c.records if r.kind == "blocker"))

        van_no_ato = _build_synthetic_msbt(
            [("L1", b"Base\x00")], include_aux=True, atr_strings_per_entry=[b"TailStr\x00"], omit_ato1_with_atr_tail=True
        )
        a_no_ato = _build_synthetic_msbt(
            [("L1", b"Base\x00"), ("L_ADD_A", b"A\x00")],
            include_aux=True,
            atr_strings_per_entry=[b"TailStr\x00", b"TailA\x00"],
            omit_ato1_with_atr_tail=True,
        )
        b_no_ato = _build_synthetic_msbt(
            [("L1", b"Base\x00"), ("L_ADD_B", b"B\x00")],
            include_aux=True,
            atr_strings_per_entry=[b"TailStr\x00", b"TailB\x00"],
            omit_ato1_with_atr_tail=True,
        )
        ana_no_ato = mmm.analyze_msbt_merge(rel, van_no_ato, a_no_ato, b_no_ato)
        self.assertEqual(ana_no_ato.strategy, "blocked")
        self.assertTrue(any("ATO1" in r.reason for r in ana_no_ato.records if r.kind == "blocker"))

    def test_05_review_p1_unmapped_atr1_tail_and_corrupt_zstd_txt2(self) -> None:
        """Review P1-1 & P1-2: unmapped ATR1 tail preservation/blocking, truncated Zstd, and corrupt TXT2."""
        rel = "Msg/CNzh/P1Test.msbt.zst"
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", seed_cn=(), seed_jp=())

            # P1-1a: Missing ATO1 with ATR1 tail pool; A only changes tail `old` -> `new` => MUST NOT omit, keep A!
            van_tail = _build_synthetic_msbt(
                [("L1", b"Text1\x00"), ("L2", b"Text2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                omit_ato1_with_atr_tail=True,
            )
            a_tail_only = _build_synthetic_msbt(
                [("L1", b"Text1\x00"), ("L2", b"Text2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"new\x00", b"keep\x00"],
                omit_ato1_with_atr_tail=True,
            )
            _write_bytes(van_dir, rel, van_tail)
            mod_a1, mod_b1 = t / "p1_a1" / "romfs", t / "p1_b1" / "romfs"
            _write_bytes(mod_a1, rel, a_tail_only)
            mod_b1.mkdir(parents=True)

            plan1 = mm.analyze_merge(van_dir, mod_a1, mod_b1)
            self.assertEqual(plan1.blocker_count, 0)
            self.assertIn(rel, plan1.files)
            self.assertEqual(plan1.files[rel].strategy, "copy_a")
            self.assertGreaterEqual(plan1.files[rel].auto_count, 1)

            out1 = t / "p1_out1"
            out1.mkdir()
            res1 = mm.export_merge(plan1, {}, out1)
            self.assertIn(rel, res1["rel_paths"])
            rb1 = mmm.parse_msbt_strict((out1 / "romfs" / rel).read_bytes(), rel_path=rel, side_label="RB")
            self.assertIn(b"new\x00", rb1.atr1_raw)
            self.assertNotIn(b"old\x00", rb1.atr1_raw)

            # Readback MUST catch tampering unmapped ATR1 tail back to `old`
            orig_build = mmm.build_merged_msbt

            def _tamper_tail(rp, vb, ab, bb, ch):
                r = orig_build(rp, vb, ab, bb, ch)
                if rp == rel:
                    r.zst_bytes = van_tail
                return r

            out1_bad = t / "p1_out1_bad"
            out1_bad.mkdir()
            with mock.patch("mod_merge_msbt.build_merged_msbt", side_effect=_tamper_tail):
                with self.assertRaises(mm.MergeValidationError):
                    mm.export_merge(plan1, {}, out1_bad)
            self.assertEqual(list(out1_bad.iterdir()), [])

            # P1-1b: A modifies L1 + tail (`old`->`new`), B modifies L2 => MUST block, NOT silently drop tail!
            a_txt_tail = _build_synthetic_msbt(
                [("L1", b"Text1A\x00"), ("L2", b"Text2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"new\x00", b"keep\x00"],
                omit_ato1_with_atr_tail=True,
            )
            b_txt = _build_synthetic_msbt(
                [("L1", b"Text1\x00"), ("L2", b"Text2B\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                omit_ato1_with_atr_tail=True,
            )
            mod_a2, mod_b2 = t / "p1_a2" / "romfs", t / "p1_b2" / "romfs"
            _write_bytes(mod_a2, rel, a_txt_tail)
            _write_bytes(mod_b2, rel, b_txt)
            plan2 = mm.analyze_merge(van_dir, mod_a2, mod_b2)
            self.assertEqual(plan2.files[rel].strategy, "blocked")
            self.assertTrue(any("ATO1" in b.reason and "ATR1" in b.reason for b in plan2.blockers))

            # P1-2a: Truncated checksummed Zstd frame (last 4 bytes stripped) & trailing garbage -> MUST block!
            valid_cksum = _build_synthetic_msbt([("L1", b"Hello\x00")], write_checksum=True)
            trunc_zst = valid_cksum[:-4]
            ana_trunc = mmm.analyze_msbt_merge(rel, None, trunc_zst, None)
            self.assertEqual(ana_trunc.strategy, "blocked")
            self.assertIn("不完整", ana_trunc.records[0].reason)

            trailing_zst = valid_cksum + b"GARBAGE"
            ana_trail = mmm.analyze_msbt_merge(rel, None, trailing_zst, None)
            self.assertEqual(ana_trail.strategy, "blocked")
            self.assertIn("多余未消费", ana_trail.records[0].reason)

            # Valid checksummed Zstd frame passes cleanly
            ana_valid_ck = mmm.analyze_msbt_merge(rel, None, valid_cksum, None)
            self.assertNotEqual(ana_valid_ck.strategy, "blocked")

            # P1-2b: Corrupt TXT2 entries -> all 4 MUST block with label & TXT2 index
            corrupt_cases = [
                ("ctrl_overflow_65535", b"Hi\x0e\x07\x00\x01\x00\xff\xff\x01\x02\x00", "参数长度 65535"),
                ("missing_nul", b"NoNullTerminator", "缺少 NUL"),
                ("zero_length", b"", "长度为 0"),
                ("invalid_utf8", b"Bad\xff\xfeUtf8\x00", "非法 UTF-8"),
            ]
            for name, bad_blob, expected_kw in corrupt_cases:
                bad_zst = _build_synthetic_msbt([("LBL_BAD", bad_blob)])
                ana_bad = mmm.analyze_msbt_merge(rel, None, bad_zst, None)
                self.assertEqual(ana_bad.strategy, "blocked", msg=f"case {name} should block")
                msg = ana_bad.records[0].reason
                self.assertIn("LBL_BAD", msg, msg=f"case {name} missing label")
                self.assertIn("#0", msg, msg=f"case {name} missing entry index")
                self.assertIn(expected_kw, msg, msg=f"case {name} unexpected reason: {msg}")

            # Structurally valid unknown control code continues to pass through losslessly
            unk_ok = b"Pre\x0e\x09\x00\x02\x00\x03\x00\xaa\xbb\xccPost\x00"
            good_unk_zst = _build_synthetic_msbt([("L_UNK", unk_ok)])
            ana_unk = mmm.analyze_msbt_merge(rel, None, good_unk_zst, None)
            self.assertEqual(ana_unk.strategy, "copy_a")
            self.assertEqual([r for r in ana_unk.records if r.kind == "blocker"], [])

    def test_06_review_p2_lbl1_bucket_unlabeled_readback_schema_alias_and_preview(self) -> None:
        """Review P2-01..P2-05: LBL1 hash bucket, added unlabeled, readback schema/encoding, alias delete, preview rows."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", seed_cn=(), seed_jp=())

            # P2-01: Label in wrong LBL1 hash bucket -> blocked
            rel_bkt = "Msg/CNzh/Bucket.msbt.zst"
            bad_bkt = _build_synthetic_msbt([("L_OK", b"Ok\x00")], wrong_bucket_label=("L_WRONG_BUCKET", 0))
            ana_bkt = mmm.analyze_msbt_merge(rel_bkt, None, bad_bkt, None)
            self.assertEqual(ana_bkt.strategy, "blocked")
            self.assertIn("L_WRONG_BUCKET", ana_bkt.records[0].reason)
            self.assertIn("哈希桶", ana_bkt.records[0].reason)

            # P2-02a: Mod A adds a new unlabeled entry -> NOT unchanged, visible preview, kept on single-side copy;
            #         cross-source rebuild with B editing L1 -> explicitly blocked (never silently dropped)!
            rel_u = "Msg/CNzh/AddedUnlab.msbt.zst"
            van_u = _build_synthetic_msbt([("L1", b"Base1\x00")])
            a_add_u = _build_synthetic_msbt([("L1", b"Base1\x00")], extra_unlabeled=[b"NewUnlabA\x00"])
            b_edit_l1 = _build_synthetic_msbt([("L1", b"ModB1\x00")])
            _write_bytes(van_dir, rel_u, van_u)

            ma_u1, mb_u1 = t / "u_a1" / "romfs", t / "u_b1" / "romfs"
            _write_bytes(ma_u1, rel_u, a_add_u)
            mb_u1.mkdir(parents=True)
            plan_u1 = mm.analyze_merge(van_dir, ma_u1, mb_u1)
            self.assertIn(rel_u, plan_u1.files)
            self.assertEqual(plan_u1.files[rel_u].strategy, "copy_a")
            self.assertEqual(plan_u1.files[rel_u].auto_count, 1)
            out_u1 = t / "u_out1"
            out_u1.mkdir()
            mm.export_merge(plan_u1, {}, out_u1)
            rb_u1 = mmm.parse_msbt_strict((out_u1 / "romfs" / rel_u).read_bytes(), rel_path=rel_u, side_label="RB")
            self.assertEqual(rb_u1.doc.txt_entries[1], b"NewUnlabA\x00")

            ma_u2, mb_u2 = t / "u_a2" / "romfs", t / "u_b2" / "romfs"
            _write_bytes(ma_u2, rel_u, a_add_u)
            _write_bytes(mb_u2, rel_u, b_edit_l1)
            plan_u2 = mm.analyze_merge(van_dir, ma_u2, mb_u2)
            self.assertEqual(plan_u2.files[rel_u].strategy, "blocked")
            self.assertTrue(any("新增无标签条目" in b.reason for b in plan_u2.blockers))

            # P2-02b: Brand-new file with conflicting label + unlabeled entry -> BASE abandons all labels -> MUST omit!
            rel_new_u = "Msg/CNzh/NewDropWithUnlab.msbt.zst"
            na_u = _build_synthetic_msbt([("L_C", b"CA\x00")], extra_unlabeled=[b"UnlabSame\x00"])
            nb_u = _build_synthetic_msbt([("L_C", b"CB\x00")], extra_unlabeled=[b"UnlabSame\x00"])
            cid_nu = mmm.make_msbt_conflict_id(rel_new_u, "L_C")
            res_nu = mmm.build_merged_msbt(rel_new_u, None, na_u, nb_u, {cid_nu: mmm.CHOICE_BASE})
            self.assertTrue(res_nu.omitted)
            self.assertIsNone(res_nu.zst_bytes)

            # P2-03: Readback catches encoding flip UTF-8 -> UTF-16LE even with identical raw bytes `b"X!\x00\x00"`!
            rel_enc = "Msg/CNzh/EncReadback.msbt.zst"
            van_enc = _build_synthetic_msbt([("LX", b"Orig\x00")])
            a_enc = _build_synthetic_msbt([("LX", b"X!\x00\x00")], utf16=False)
            tampered_utf16 = _build_synthetic_msbt([("LX", b"X!\x00\x00")], utf16=True)
            _write_bytes(van_dir, rel_enc, van_enc)
            ma_e, mb_e = t / "e_a" / "romfs", t / "e_b" / "romfs"
            _write_bytes(ma_e, rel_enc, a_enc)
            mb_e.mkdir(parents=True)
            plan_e = mm.analyze_merge(van_dir, ma_e, mb_e)
            orig_build = mmm.build_merged_msbt

            def _flip_enc(rp, vb, ab, bb, ch):
                r = orig_build(rp, vb, ab, bb, ch)
                if rp == rel_enc:
                    r.zst_bytes = tampered_utf16
                return r

            out_e = t / "e_out"
            out_e.mkdir()
            with mock.patch("mod_merge_msbt.build_merged_msbt", side_effect=_flip_enc):
                with self.assertRaises(mm.MergeValidationError) as ctx:
                    mm.export_merge(plan_e, {}, out_e)
            self.assertIn("字符编码", str(ctx.exception))
            self.assertEqual(list(out_e.iterdir()), [])

            # P2-04: Deleting one shared-index alias + editing another label in file with unknown section -> NOT falsely blocked!
            rel_al = "Msg/CNzh/AliasDeleteCust.msbt.zst"
            van_al = _build_synthetic_msbt(
                [("L_SH1", b"Shared\x00"), ("L_OTHER", b"OtherBase\x00")],
                aliases=[("L_SH2", 0)],
                unknown_section=("CUST", b"KEEP_CUST_DATA"),
            )
            da_al = msbt.load_doc_bytes(van_al, compressed=True)
            da_al.remove_label("L_SH1")
            db_al = msbt.load_doc_bytes(van_al, compressed=True)
            db_al.txt_entries[1] = b"OtherModB\x00"
            _write_bytes(van_dir, rel_al, van_al)
            ma_al, mb_al = t / "al_a" / "romfs", t / "al_b" / "romfs"
            _write_bytes(ma_al, rel_al, msb.compress_msbt_doc(da_al))
            _write_bytes(mb_al, rel_al, msb.compress_msbt_doc(db_al))
            plan_al = mm.analyze_merge(van_dir, ma_al, mb_al)
            self.assertEqual(plan_al.blocker_count, 0)
            self.assertEqual(plan_al.files[rel_al].strategy, "merge_msbt")
            out_al = t / "al_out"
            out_al.mkdir()
            mm.export_merge(plan_al, {}, out_al)
            rb_al = mmm.parse_msbt_strict((out_al / "romfs" / rel_al).read_bytes(), rel_path=rel_al, side_label="RB")
            self.assertEqual(set(rb_al.label_to_idx), {"L_SH2", "L_OTHER"})
            self.assertEqual(rb_al.blob("L_SH2"), b"Shared\x00")
            self.assertEqual(rb_al.blob("L_OTHER"), b"OtherModB\x00")
            self.assertEqual(rb_al.unknown_sections["CUST"], b"KEEP_CUST_DATA")

            # P2-05: Single-side edit ONLY to original unlabeled entry or ONLY to unknown section -> visible auto preview!
            rel_p5a = "Msg/CNzh/OnlyUnlabEdit.msbt.zst"
            rel_p5b = "Msg/CNzh/OnlyCustEdit.msbt.zst"
            _write_bytes(van_dir, rel_p5a, _build_synthetic_msbt([("L1", b"Same\x00")], extra_unlabeled=[b"OrigU\x00"]))
            _write_bytes(van_dir, rel_p5b, _build_synthetic_msbt([("L1", b"Same\x00")], unknown_section=("CUST", b"OLD")))
            ma_p5, mb_p5 = t / "p5_a" / "romfs", t / "p5_b" / "romfs"
            _write_bytes(ma_p5, rel_p5a, _build_synthetic_msbt([("L1", b"Same\x00")], extra_unlabeled=[b"ModU\x00"]))
            _write_bytes(ma_p5, rel_p5b, _build_synthetic_msbt([("L1", b"Same\x00")], unknown_section=("CUST", b"NEW")))
            mb_p5.mkdir(parents=True)
            plan_p5 = mm.analyze_merge(van_dir, ma_p5, mb_p5)
            self.assertEqual(plan_p5.blocker_count, 0)
            self.assertEqual(plan_p5.files[rel_p5a].auto_count, 1)
            self.assertEqual(len(plan_p5.files[rel_p5a].items), 1)
            self.assertEqual(plan_p5.files[rel_p5b].auto_count, 1)
            self.assertEqual(len(plan_p5.files[rel_p5b].items), 1)

            # P3 headless check: real text literally equal to "（不存在）" has base_absent=False and disambiguated display!
            rel_p3 = "Msg/CNzh/LiteralMarker.msbt.zst"
            lit_absent_blob = mmm.MSBT_ABSENT_DISPLAY.encode("utf-8") + b"\x00"
            _write_bytes(van_dir, rel_p3, _build_synthetic_msbt([("L_LIT", lit_absent_blob)]))
            ma_p3, mb_p3 = t / "p3_a" / "romfs", t / "p3_b" / "romfs"
            _write_bytes(ma_p3, rel_p3, _build_synthetic_msbt([("L_LIT", b"ValA\x00"), ("L_REAL_NEW", b"NewA\x00")]))
            _write_bytes(mb_p3, rel_p3, _build_synthetic_msbt([("L_LIT", b"ValB\x00"), ("L_REAL_NEW", b"NewB\x00")]))
            plan_p3 = mm.analyze_merge(van_dir, ma_p3, mb_p3)
            cid_lit = mm.make_conflict_id(rel_p3, "MSBT", "", "L_LIT", "text")
            cid_real_new = mm.make_conflict_id(rel_p3, "MSBT", "", "L_REAL_NEW", "text")
            self.assertFalse(plan_p3.conflicts[cid_lit].base_absent)
            self.assertTrue(plan_p3.conflicts[cid_real_new].base_absent)
            self.assertIn("字面文本", plan_p3.conflicts[cid_lit].base_val)
            self.assertEqual(plan_p3.conflicts[cid_real_new].base_val, mmm.MSBT_ABSENT_DISPLAY)

    def test_07_review_r2_ineffective_ato1_whole_source_symmetry_and_sec_cnt(self) -> None:
        """Review R2 P1-01, P2-01, P2-02: abnormal ATO1 tail protection, whole-source A/B symmetry, and sec_cnt."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", seed_cn=(), seed_jp=())

            # R2 P1-01: All 3 abnormal ATO1 forms (empty, all 0xFFFFFFFF, non-string-only offsets)
            ato1_cases = [
                ("empty_ato1", b""),
                ("all_ffffffff", struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF)),
                ("non_string_only", struct.pack("<5I", 0, 1, 2, 3, 4)),
                ("skip_offset0", struct.pack("<I", 4)),
            ]
            for cname, bad_ato1 in ato1_cases:
                rel = f"Msg/CNzh/R2_{cname}.msbt.zst"
                van_zst = _build_synthetic_msbt(
                    [("L1", b"Text1\x00"), ("L2", b"Text2\x00")],
                    include_aux=True,
                    atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                    custom_ato1_bytes=bad_ato1,
                )
                a_tail_only = _build_synthetic_msbt(
                    [("L1", b"Text1\x00"), ("L2", b"Text2\x00")],
                    include_aux=True,
                    atr_strings_per_entry=[b"new\x00", b"keep\x00"],
                    custom_ato1_bytes=bad_ato1,
                )
                b_text_only = _build_synthetic_msbt(
                    [("L1", b"Text1\x00"), ("L2", b"Text2B\x00")],
                    include_aux=True,
                    atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                    custom_ato1_bytes=bad_ato1,
                )
                a_add_lbl = _build_synthetic_msbt(
                    [("L1", b"Text1\x00"), ("L2", b"Text2\x00"), ("L_ADD_A", b"AddA\x00")],
                    include_aux=True,
                    atr_strings_per_entry=[b"old\x00", b"keep\x00", b"AttrA\x00"],
                    custom_ato1_bytes=bad_ato1,
                )
                b_add_lbl = _build_synthetic_msbt(
                    [("L1", b"Text1\x00"), ("L2", b"Text2\x00"), ("L_ADD_B", b"AddB\x00")],
                    include_aux=True,
                    atr_strings_per_entry=[b"old\x00", b"keep\x00", b"AttrB\x00"],
                    custom_ato1_bytes=bad_ato1,
                )
                _write_bytes(van_dir, rel, van_zst)

                # (1) A only modifies tail old -> new: MUST NOT omit, must export & preserve `new`!
                ma1, mb1 = t / f"{cname}_a1" / "romfs", t / f"{cname}_b1" / "romfs"
                _write_bytes(ma1, rel, a_tail_only)
                mb1.mkdir(parents=True)
                p1 = mm.analyze_merge(van_dir, ma1, mb1)
                self.assertEqual(p1.blocker_count, 0, msg=cname)
                self.assertIn(rel, p1.files, msg=cname)
                self.assertEqual(p1.files[rel].strategy, "copy_a", msg=cname)
                self.assertGreaterEqual(p1.files[rel].auto_count, 1, msg=cname)
                o1 = t / f"{cname}_o1"
                o1.mkdir()
                r1 = mm.export_merge(p1, {}, o1)
                self.assertIn(rel, r1["rel_paths"], msg=cname)
                rb1 = mmm.parse_msbt_strict((o1 / "romfs" / rel).read_bytes(), rel_path=rel, side_label="RB")
                self.assertIn(b"new\x00", rb1.atr1_raw, msg=cname)

                # (2) A modifies tail, B modifies text: MUST block (never silently drop tail)!
                ma2, mb2 = t / f"{cname}_a2" / "romfs", t / f"{cname}_b2" / "romfs"
                _write_bytes(ma2, rel, a_tail_only)
                _write_bytes(mb2, rel, b_text_only)
                p2 = mm.analyze_merge(van_dir, ma2, mb2)
                self.assertEqual(p2.files[rel].strategy, "blocked", msg=cname)

                # (3) A & B each add a label with independent tail attributes: MUST block (never corrupt pointers)!
                ma3, mb3 = t / f"{cname}_a3" / "romfs", t / f"{cname}_b3" / "romfs"
                _write_bytes(ma3, rel, a_add_lbl)
                _write_bytes(mb3, rel, b_add_lbl)
                p3 = mm.analyze_merge(van_dir, ma3, mb3)
                self.assertEqual(p3.files[rel].strategy, "blocked", msg=cname)

            # R2 P2-01a: Both sides add new file with unknown CUST; Full has {L, EXTRA}, Simple has {L}
            # Must allow analysis & symmetric whole-source export in BOTH (Full, Simple) and (Simple, Full) orders!
            rel_sym_new = "Msg/CNzh/R2SymNew.msbt.zst"
            full_new = _build_synthetic_msbt(
                [("L", b"a\x00"), ("EXTRA", b"2\x00")], unknown_section=("CUST", b"SAME_CUST")
            )
            simple_new = _build_synthetic_msbt(
                [("L", b"b\x00")], unknown_section=("CUST", b"SAME_CUST")
            )
            cid_sym_new = mm.make_conflict_id(rel_sym_new, "MSBT", "", "L", "text")
            for tag, first_bytes, second_bytes, pick_full in (
                ("full_first", full_new, simple_new, mm.CHOICE_A),
                ("simple_first", simple_new, full_new, mm.CHOICE_B),
            ):
                ma, mb = t / f"symnew_{tag}_a" / "romfs", t / f"symnew_{tag}_b" / "romfs"
                _write_bytes(ma, rel_sym_new, first_bytes)
                _write_bytes(mb, rel_sym_new, second_bytes)
                plan_s = mm.analyze_merge(van_dir, ma, mb)
                self.assertEqual(plan_s.blocker_count, 0, msg=tag)
                self.assertEqual(plan_s.conflict_count, 1, msg=tag)
                out_s = t / f"symnew_{tag}_out"
                out_s.mkdir()
                mm.export_merge(plan_s, {cid_sym_new: pick_full}, out_s)
                # Must reuse the exact Full source bytes verbatim!
                self.assertEqual((out_s / "romfs" / rel_sym_new).read_bytes(), full_new, msg=tag)

            # R2 P2-01b: Same symmetry check WITH vanilla baseline `{L: base} + CUST`
            rel_sym_van = "Msg/CNzh/R2SymVan.msbt.zst"
            van_cust = _build_synthetic_msbt([("L", b"base\x00")], unknown_section=("CUST", b"SAME_CUST"))
            _write_bytes(van_dir, rel_sym_van, van_cust)
            cid_sym_van = mm.make_conflict_id(rel_sym_van, "MSBT", "", "L", "text")
            for tag, first_bytes, second_bytes, pick_full, pick_other in (
                ("van_full_first", full_new, simple_new, mm.CHOICE_A, mm.CHOICE_B),
                ("van_simple_first", simple_new, full_new, mm.CHOICE_B, mm.CHOICE_A),
            ):
                ma, mb = t / f"symvan_{tag}_a" / "romfs", t / f"symvan_{tag}_b" / "romfs"
                _write_bytes(ma, rel_sym_van, first_bytes)
                _write_bytes(mb, rel_sym_van, second_bytes)
                plan_v = mm.analyze_merge(van_dir, ma, mb)
                self.assertEqual(plan_v.blocker_count, 0, msg=tag)
                out_ok = t / f"symvan_{tag}_ok"
                out_ok.mkdir()
                mm.export_merge(plan_v, {cid_sym_van: pick_full}, out_ok)
                self.assertEqual((out_ok / "romfs" / rel_sym_van).read_bytes(), full_new, msg=tag)

                # Picking the non-Full side requires appending EXTRA to vanilla with CUST -> blocks symmetrically!
                out_blk = t / f"symvan_{tag}_blk"
                out_blk.mkdir()
                with self.assertRaises(mm.MergeBlockedError, msg=tag):
                    mm.export_merge(plan_v, {cid_sym_van: pick_other}, out_blk)
                self.assertEqual(list(out_blk.iterdir()), [], msg=tag)

            # R2 P2-02: Decremented header section count leaving undeclared trailing AOCM section MUST block!
            src_real = CN_DIR / "SideStory_Talimun.msbt.zst"
            if not src_real.is_file():
                src_real = CN_DIR / "Job.msbt.zst"
            raw_real = bytearray(msb.decompress_zstd(src_real.read_bytes()))
            orig_sec_cnt = struct.unpack_from("<H", raw_real, 14)[0]
            self.assertGreaterEqual(orig_sec_cnt, 6)
            struct.pack_into("<H", raw_real, 14, orig_sec_cnt - 1)
            bad_sec_cnt_zst = msb.compress_msbt_bytes(bytes(raw_real))

            rel_sec = f"Msg/CNzh/{src_real.name}"
            ana_sec = mmm.analyze_msbt_merge(rel_sec, None, bad_sec_cnt_zst, None)
            self.assertEqual(ana_sec.strategy, "blocked")
            self.assertEqual(ana_sec.records[0].section, "HEADER")
            self.assertIn("区段数量声明与文件长度不符", ana_sec.records[0].reason)

            # Non-padding byte inside trailing alignment area MUST also block!
            raw_pad_bad = bytearray(msb.decompress_zstd(_build_synthetic_msbt([("L1", b"Hi\x00")])))
            # Synthetic TXT2 ends with alignment 0xAB padding; overwrite last byte with non-padding 0x55
            self.assertEqual(raw_pad_bad[-1], 0xAB)
            raw_pad_bad[-1] = 0x55
            ana_pad = mmm.analyze_msbt_merge("Msg/CNzh/BadPad.msbt.zst", None, msb.compress_msbt_bytes(bytes(raw_pad_bad)), None)
            self.assertEqual(ana_pad.strategy, "blocked")
            self.assertIn("非填充字节", ana_pad.records[0].reason)

    def test_08_review_r3_equal_coverage_shared_index_symmetry_and_ato1_wording(self) -> None:
        """Review R3 P2-01 & P3-01: equal-coverage shared-index template selection symmetry and unified ATO1 wording."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", seed_cn=(), seed_jp=())

            # R3 P2-01: Two brand-new files with identical CUST, 3 labels (X, Y, Z), 2 TXT2 entries
            # Side 1: X=1(idx0), Y=1(idx0), Z=2(idx1)
            # Side 2: X=3(idx0), Y=4(idx1), Z=4(idx1)
            rel = "Msg/CNzh/R3EqualCov.msbt.zst"
            side1 = _build_synthetic_msbt(
                [("X", b"1\x00"), ("Z", b"2\x00")],
                aliases=[("Y", 0)],
                unknown_section=("CUST", b"SAME_CUST_16BYTE"),
            )
            side2 = _build_synthetic_msbt(
                [("X", b"3\x00"), ("Y", b"4\x00")],
                aliases=[("Z", 1)],
                unknown_section=("CUST", b"SAME_CUST_16BYTE"),
            )

            cid_x = mm.make_conflict_id(rel, "MSBT", "", "X", "text")
            cid_y = mm.make_conflict_id(rel, "MSBT", "", "Y", "text")
            cid_z = mm.make_conflict_id(rel, "MSBT", "", "Z", "text")

            for order_tag, a_bytes, b_bytes, s1_ch, s2_ch in (
                ("ab", side1, side2, mm.CHOICE_A, mm.CHOICE_B),
                ("ba", side2, side1, mm.CHOICE_B, mm.CHOICE_A),
            ):
                ma, mb = t / f"r3_{order_tag}_a" / "romfs", t / f"r3_{order_tag}_b" / "romfs"
                _write_bytes(ma, rel, a_bytes)
                _write_bytes(mb, rel, b_bytes)
                plan = mm.analyze_merge(van_dir, ma, mb)
                self.assertEqual(plan.blocker_count, 0, msg=order_tag)
                self.assertEqual(plan.conflict_count, 3, msg=order_tag)

                # Case 1: Target X=1, Y=4, Z=4 (realizable via side2 template without detaching!)
                out_144 = t / f"r3_{order_tag}_144"
                out_144.mkdir()
                mm.export_merge(plan, {cid_x: s1_ch, cid_y: s2_ch, cid_z: s2_ch}, out_144)
                rb_144 = mmm.parse_msbt_strict((out_144 / "romfs" / rel).read_bytes(), rel_path=rel, side_label="RB")
                self.assertEqual((rb_144.blob("X"), rb_144.blob("Y"), rb_144.blob("Z")), (b"1\x00", b"4\x00", b"4\x00"))
                self.assertEqual(rb_144.unknown_sections["CUST"], b"SAME_CUST_16BYTE")

                # Case 2: Target X=1, Y=1, Z=4 (realizable via side1 template without detaching!)
                out_114 = t / f"r3_{order_tag}_114"
                out_114.mkdir()
                mm.export_merge(plan, {cid_x: s1_ch, cid_y: s1_ch, cid_z: s2_ch}, out_114)
                rb_114 = mmm.parse_msbt_strict((out_114 / "romfs" / rel).read_bytes(), rel_path=rel, side_label="RB")
                self.assertEqual((rb_114.blob("X"), rb_114.blob("Y"), rb_114.blob("Z")), (b"1\x00", b"1\x00", b"4\x00"))
                self.assertEqual(rb_114.unknown_sections["CUST"], b"SAME_CUST_16BYTE")

                # Case 3: Target X=1, Y=4, Z=2 (3 distinct values -> neither 2-entry template works -> blocks in both orders!)
                out_142 = t / f"r3_{order_tag}_142"
                out_142.mkdir()
                with self.assertRaises(mm.MergeBlockedError, msg=order_tag):
                    mm.export_merge(plan, {cid_x: s1_ch, cid_y: s2_ch, cid_z: s1_ch}, out_142)
                self.assertEqual(list(out_142.iterdir()), [], msg=order_tag)

            # R3 P3-01: Invalid all-0xFFFFFFFF ATO1 (has_ato1=True) uses unified accurate wording (not "缺少 ATO1")
            rel_ato = "Msg/CNzh/R3BadAtoWording.msbt.zst"
            bad_ato = struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF)
            van_ato = _build_synthetic_msbt(
                [("L1", b"Base1\x00"), ("L2", b"Base2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                custom_ato1_bytes=bad_ato,
            )
            a_ato = _build_synthetic_msbt(
                [("L1", b"Base1\x00"), ("L2", b"Base2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"new\x00", b"keep\x00"],
                custom_ato1_bytes=bad_ato,
            )
            b_ato = _build_synthetic_msbt(
                [("L1", b"Base1\x00"), ("L2", b"Mod2\x00")],
                include_aux=True,
                atr_strings_per_entry=[b"old\x00", b"keep\x00"],
                custom_ato1_bytes=bad_ato,
            )
            parsed_ato = mmm.parse_msbt_strict(van_ato, rel_path=rel_ato, side_label="原版")
            self.assertTrue(parsed_ato.aux_schema.has_ato1)
            self.assertTrue(parsed_ato.aux_schema.atr_has_unmapped_tail)

            ana_ato = mmm.analyze_msbt_merge(rel_ato, van_ato, a_ato, b_ato)
            self.assertEqual(ana_ato.strategy, "blocked")
            blk_reasons = [r.reason for r in ana_ato.records if r.kind == "blocker"]
            self.assertTrue(any(mmm._UNMAPPED_ATO1_MSG in msg for msg in blk_reasons))
            self.assertFalse(any("缺少 ATO1" in msg or "缺少 [ATO1]" in msg for msg in blk_reasons))


class MsbtMergeGuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_msbt_fixtures():
            self.skipTest("Local vanilla CNzh/JPja MSBT or GameData fixtures missing")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name} called with args={args!r}")
        return _boom

    def _pump_tk(self, app: tk.Misc) -> None:
        # Use non-blocking Tcl dooneevent(DONT_WAIT) so consecutive Tk roots on macOS never block in AppKit.
        flags = tk._tkinter.ALL_EVENTS | tk._tkinter.DONT_WAIT
        for _ in range(64):
            if not app.tk.dooneevent(flags):
                break

    def _wait_idle(self, app: tk.Misc, frame, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while frame._is_busy():
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for background analysis/export worker")
            self._pump_tk(app)
            time.sleep(0.02)
        self._pump_tk(app)

    def test_gui_mixed_bin_msbt_workflow_details_filters_batch_undo_and_stale_guard(self) -> None:
        """GUI smoke: mixed BIN+MSBT conflicts, multiline detail/dialog, filter, selection-only batch, undo, stale re-analyze."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", seed_cn=("Job.msbt.zst",), seed_jp=("Job.msbt.zst",))
            rel_cn = "Msg/CNzh/Job.msbt.zst"
            rel_bin = "GameData/Job.bin"

            van_job = gb.read_bin(van_dir / rel_bin)
            j1 = van_job.table("兵種").rows[0].key
            base_mov = int(van_job.table("兵種").rows[0].values["移動"])

            van_msbt = msbt.load_doc_bytes((van_dir / rel_cn).read_bytes(), compressed=True)
            name_lbls = sorted(k for k in van_msbt.labels if not k.startswith("MJID_H_"))
            help_lbls = sorted(k for k in van_msbt.labels if k.startswith("MJID_H_"))
            lbl_n1, lbl_n2, lbl_lit, lbl_h1 = name_lbls[0], name_lbls[1], name_lbls[2], help_lbls[0]

            # Seed lbl_lit in vanilla with literal text "（不存在）" to verify Review P3 in GUI
            lit_absent_blob = mmm.MSBT_ABSENT_DISPLAY.encode("utf-8") + b"\x00"
            _set_raw_blob_on_doc(van_msbt, lbl_lit, lit_absent_blob)
            _write_bytes(van_dir, rel_cn, msb.compress_msbt_doc(van_msbt))

            active_mod = t / "active_mod" / "romfs"
            _write_bytes(active_mod, rel_bin, gb.write_bin(van_job))

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            # BIN conflict on j1.移動
            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            ja.table("兵種").rows[0].values["移動"] = base_mov + 1
            jb.table("兵種").rows[0].values["移動"] = base_mov + 2
            _write_bytes(mod_a, rel_bin, gb.write_bin(ja))
            _write_bytes(mod_b, rel_bin, gb.write_bin(jb))

            # MSBT: 2 auto (n1, n2) + 3 conflicts (multiline h1, literal "（不存在）" lbl_lit, and newly added MJID_GUI_NEW_CONF)
            arg0 = b"\x0e\x01\x00\x00\x00\x00\x00"
            long_a = "第一行说明：字面{0}\n第二行真实参数".encode("utf-8") + arg0 + "与超长多行文本测试A\n第三行结尾A".encode("utf-8") + b"\x00"
            long_b = "第一行说明：字面{0}\n第二行真实参数".encode("utf-8") + arg0 + "与超长多行文本测试B\n第三行结尾B".encode("utf-8") + b"\x00"

            da = copy.deepcopy(van_msbt)
            _set_raw_blob_on_doc(da, lbl_n1, "剑客".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(da, lbl_h1, long_a)
            _set_raw_blob_on_doc(da, lbl_lit, "字面改A".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(da, "MJID_GUI_NEW_CONF", "新增A".encode("utf-8") + b"\x00")
            _write_bytes(mod_a, rel_cn, msb.compress_msbt_doc(da))

            db = copy.deepcopy(van_msbt)
            _set_raw_blob_on_doc(db, lbl_n2, "铁骑".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(db, lbl_h1, long_b)
            _set_raw_blob_on_doc(db, lbl_lit, "字面改B".encode("utf-8") + b"\x00")
            _set_raw_blob_on_doc(db, "MJID_GUI_NEW_CONF", "新增B".encode("utf-8") + b"\x00")
            _write_bytes(mod_b, rel_cn, msb.compress_msbt_doc(db))

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=active_mod, initial_mode="job_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                # Make unsaved edit in Job editor (must remain untouched)
                assert app._job_editor is not None and app._job_editor.session is not None
                app._job_editor.session.update_job_fields(j1, {"力": 88})

                app._select_mode("merge")
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None

                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                assert frame._plan is not None
                # Mixed BIN (1) + MSBT (3) = 4 total conflicts; 2 auto MSBT items
                self.assertEqual(frame._plan.conflict_count, 4)
                self.assertEqual(frame._plan.auto_count, 2)
                self.assertIn("4 / 4", str(frame._sum_conflict_lbl.cget("text")))
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                cid_bin = mm.make_conflict_id(rel_bin, "兵種", "", f"key:{j1}", "移動")
                cid_h1 = mm.make_conflict_id(rel_cn, "MSBT", "", lbl_h1, "text")
                cid_lit = mm.make_conflict_id(rel_cn, "MSBT", "", lbl_lit, "text")
                cid_new = mm.make_conflict_id(rel_cn, "MSBT", "", "MJID_GUI_NEW_CONF", "text")

                # Check multiline detail text & full-value popup dialog for cid_h1
                frame.item_tree.selection_set((cid_h1,))
                frame._on_item_select()
                det = frame.detail_text.get("1.0", "end")
                self.assertIn("字面{0}", det)
                self.assertIn("⟦参数:0⟧", det)
                self.assertIn("第三行结尾A", det)
                self.assertIn("第三行结尾B", det)

                # Open full value popup and verify content, then close it
                before_wins = set(frame.winfo_children())
                frame._open_full_value_dialog()
                app.update_idletasks()
                after_wins = [w for w in frame.winfo_children() if w not in before_wins and isinstance(w, tk.Toplevel)]
                self.assertEqual(len(after_wins), 1)
                popup = after_wins[0]
                popup_texts = [w for w in popup.winfo_children() if isinstance(w, tk.Text)]
                self.assertEqual(len(popup_texts), 1)
                self.assertIn("第三行结尾B", popup_texts[0].get("1.0", "end"))
                popup.withdraw()
                popup.destroy()
                app.update_idletasks()

                # Filter by keyword matching MSBT text ("超长多行文本测试B") + only conflicts
                frame._only_conflicts_var.set(True)
                frame._keyword_var.set("超长多行文本测试B")
                frame._refresh_item_tree()
                self.assertEqual(list(frame.item_tree.get_children()), [cid_h1])

                # Apply B strictly to selected cid_h1 -> hidden conflicts remain unresolved, export stays disabled!
                frame.item_tree.selection_set((cid_h1,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)
                self.assertEqual(frame._choices, {cid_h1: mm.CHOICE_B})
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                self.assertIn("3 / 4", str(frame._sum_conflict_lbl.cget("text")))

                # Clear filter -> cid_h1 choice preserved!
                frame._keyword_var.set("")
                frame._only_conflicts_var.set(False)
                frame._refresh_item_tree()
                self.assertEqual(frame._choices.get(cid_h1), mm.CHOICE_B)

                # Review P3: batch-choose BASE on BOTH cid_lit (real text "（不存在）") and cid_new (genuinely absent)!
                frame.item_tree.selection_set((cid_lit, cid_new))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_BASE), 2)
                lit_vals = frame.item_tree.item(cid_lit, "values")
                new_vals = frame.item_tree.item(cid_new, "values")
                self.assertNotEqual(lit_vals[8], mmm.MSBT_DROP_ADDED_DISPLAY)
                self.assertIn("字面文本", lit_vals[8])
                self.assertEqual(new_vals[8], mmm.MSBT_DROP_ADDED_DISPLAY)

                # Detail panel for cid_lit must also show literal text, NOT 不保留新增
                frame.item_tree.selection_set((cid_lit,))
                frame._on_item_select()
                det_lit = frame.detail_text.get("1.0", "end")
                self.assertNotIn(mmm.MSBT_DROP_ADDED_DISPLAY, det_lit)
                self.assertIn("字面文本", det_lit)

                # Resolve remaining BIN conflict cid_bin with A -> export becomes enabled!
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_A), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Undo on cid_bin ONLY -> export disables again, MSBT choices stay intact
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                self.assertEqual(frame.clear_choice_on_selection(), 1)
                self.assertNotIn(cid_bin, frame._choices)
                self.assertEqual(frame._choices.get(cid_h1), mm.CHOICE_B)
                self.assertEqual(frame._choices.get(cid_new), mm.CHOICE_BASE)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Re-select A on cid_bin
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_A), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Modify source Mod A MSBT on disk after analysis -> export MUST fail with stale error & keep choices!
                da_stale = copy.deepcopy(da)
                _set_raw_blob_on_doc(da_stale, lbl_n1, "篡改后剑客".encode("utf-8") + b"\x00")
                _write_bytes(mod_a, rel_cn, msb.compress_msbt_doc(da_stale))

                out_stale = t / "gui_out_stale"
                out_stale.mkdir()
                errs: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_stale)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda title, msg, **_kw: errs.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=self._fail_unexpected_modal("showinfo")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(errs), 1)
                self.assertIn("重新点击「分析」", errs[0][1])
                self.assertEqual(list(out_stale.iterdir()), [])
                # User choices preserved on failure!
                self.assertEqual(
                    frame._choices,
                    {cid_h1: mm.CHOICE_B, cid_lit: mm.CHOICE_BASE, cid_new: mm.CHOICE_BASE, cid_bin: mm.CHOICE_A},
                )

                # Re-analyze after source edit, re-apply choices, and export cleanly!
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                frame.item_tree.selection_set((cid_h1,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                frame.item_tree.selection_set((cid_lit, cid_new))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)

                out_ok = t / "gui_out_ok"
                out_ok.mkdir()
                infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_ok)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos), 1)
                rb_msbt = msbt.load_doc_bytes((out_ok / "romfs" / rel_cn).read_bytes(), compressed=True)
                self.assertEqual(rb_msbt.txt_entries[rb_msbt.labels[lbl_n1]], "篡改后剑客".encode("utf-8") + b"\x00")
                self.assertEqual(rb_msbt.txt_entries[rb_msbt.labels[lbl_n2]], "铁骑".encode("utf-8") + b"\x00")
                self.assertEqual(rb_msbt.txt_entries[rb_msbt.labels[lbl_h1]], long_b)
                self.assertEqual(rb_msbt.txt_entries[rb_msbt.labels[lbl_lit]], lit_absent_blob)
                self.assertNotIn("MJID_GUI_NEW_CONF", rb_msbt.labels)
                rb_bin = gb.read_bin(out_ok / "romfs" / rel_bin)
                self.assertEqual(rb_bin.table("兵種").rows[0].values["移動"], base_mov + 1)

                # Unsaved Job editor state completely intact
                self.assertTrue(app._job_editor.has_unsaved_changes())
                self.assertEqual(app._job_editor.session.find_job_row(j1).values["力"], 88)
            finally:
                try:
                    if app.winfo_exists():
                        app.destroy()
                except tk.TclError:
                    pass

    def test_single_side_new_msbt_aux_passthrough_and_veyle_compat(self) -> None:
        """Single-side new MSBT with ATR1 strict error degrades to warning passthrough; conflicting pair still blocks."""
        veyle_dir = ROOT / "FEFW-Veyle"
        sample_p = veyle_dir / "romfs" / "Msg" / "CNzh" / "SE_Dit_Vey_CBA.msbt.zst"
        if not sample_p.is_file():
            self.skipTest("FEFW-Veyle fixture not present")
        raw_bytes = sample_p.read_bytes()
        rel = "Msg/CNzh/SE_Dit_Vey_CBA.msbt.zst"

        # 1. Single-side new -> degraded warning, copy_a, verbatim passthrough
        ana_a = mmm.analyze_msbt_merge(rel, None, raw_bytes, None)
        self.assertFalse(ana_a.unchanged)
        self.assertEqual(ana_a.strategy, "copy_a")
        self.assertEqual(len(ana_a.warnings), 1)
        self.assertIn("ATR1", ana_a.warnings[0])

        br = mmm.build_merged_msbt(rel, None, raw_bytes, None, {})
        self.assertTrue(br.raw_passthrough)
        self.assertEqual(br.zst_bytes, raw_bytes)
        self.assertEqual(len(br.passthrough_warnings), 1)

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ok_p = t / "ok.msbt.zst"
            ok_p.write_bytes(raw_bytes)
            mmm.verify_msbt_readback(rel, ok_p, br)

            bad_p = t / "bad.msbt.zst"
            bad_p.write_bytes(raw_bytes[:-1] + bytes([raw_bytes[-1] ^ 0xFF]))
            with self.assertRaises(mmm.MsbtReadbackError):
                mmm.verify_msbt_readback(rel, bad_p, br)

        # 2. Byte-identical new on both sides -> copy_same with warning
        ana_same = mmm.analyze_msbt_merge(rel, None, raw_bytes, raw_bytes)
        self.assertEqual(ana_same.strategy, "copy_same")
        self.assertEqual(len(ana_same.warnings), 1)

        # 3. Two differing new files -> MUST still block
        other_p = veyle_dir / "romfs" / "Msg" / "CNzh" / "SE_Kai_Vey_CBA.msbt.zst"
        if other_p.is_file():
            ana_diff = mmm.analyze_msbt_merge(rel, None, raw_bytes, other_p.read_bytes())
            self.assertEqual(ana_diff.strategy, "blocked")

        # 4. Full FEFW-Veyle vs empty Mod B: analyze + preflight + export succeed with 0 blockers & 0 errors
        import mod_merge_preflight as mmpf

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)
            plan = mm.analyze_merge(ROOT, veyle_dir, empty_b)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 0)

            rep = mmpf.preflight_merge(plan, {})
            self.assertEqual(rep.status, mmpf.STATUS_PASSED_WITH_WARNINGS)
            fatal = [i for i in rep.issues if i.severity in (mmpf.SEV_BLOCKER, mmpf.SEV_ERROR)]
            self.assertEqual(fatal, [])
            msbt_warns = [i for i in rep.issues if i.category == mmpf.CAT_MSBT_WARNING]
            self.assertEqual(len(msbt_warns), 60)

            out_dir = t / "veyle_out"
            out_dir.mkdir()
            res = mm.export_merge(plan, {}, out_dir)
            self.assertTrue((out_dir / "romfs" / rel).is_file())
            self.assertEqual((out_dir / "romfs" / rel).read_bytes(), raw_bytes)
            self.assertEqual(len(res["warning_details"]), 60)

    def test_r1_p1_03_corrupt_txt2_with_dup_atr1_still_blocks(self) -> None:
        """Round 1 P1-03: Phase 1 structural/TXT2 corruption MUST stay blocked even with duplicate ATR1."""
        rel = "Msg/CNzh/P103.msbt.zst"
        bad_txt_blob = b"Bad\xffUtf8\x00"

        # 1. Corrupt TXT2 alone -> blocked
        bad_only = _build_synthetic_msbt([("L_BAD", bad_txt_blob)])
        ana1 = mmm.analyze_msbt_merge(rel, None, bad_only, None)
        self.assertEqual(ana1.strategy, "blocked")
        with self.assertRaises(mmm.MsbtBlockError):
            mmm.build_merged_msbt(rel, None, bad_only, None, {})

        # 2. Same corrupt TXT2 + duplicate ATR1 section -> MUST STILL be blocked (never raw_passthrough!)
        import zstandard

        base_msbt = zstandard.ZstdDecompressor().decompress(
            _build_synthetic_msbt([("L_BAD", bad_txt_blob)], include_aux=True)
        )
        # Extract first ATR1 block from MSBT raw binary and append a duplicate ATR1 section
        pos = 32
        sec_cnt = struct.unpack_from("<H", base_msbt, 14)[0]
        atr_block = b""
        for _ in range(sec_cnt):
            tag = base_msbt[pos : pos + 4]
            ssz = struct.unpack_from("<I", base_msbt, pos + 4)[0]
            blk_len = 16 + ((ssz + 15) & ~15)
            if tag == b"ATR1":
                atr_block = base_msbt[pos : pos + blk_len]
                break
            pos += blk_len
        self.assertTrue(atr_block)
        dup_raw = bytearray(base_msbt + atr_block)
        struct.pack_into("<H", dup_raw, 14, sec_cnt + 1)
        struct.pack_into("<I", dup_raw, 18, len(dup_raw))
        dup_zst = zstandard.ZstdCompressor(level=3).compress(bytes(dup_raw))

        ana2 = mmm.analyze_msbt_merge(rel, None, dup_zst, None)
        self.assertEqual(ana2.strategy, "blocked")
        with self.assertRaises(mmm.MsbtBlockError):
            mmm.build_merged_msbt(rel, None, dup_zst, None, {})

        # 3. Valid TXT2 + ATR1 section length out-of-bounds -> Phase 1 framing error MUST stay blocked
        good_msbt = bytearray(
            zstandard.ZstdDecompressor().decompress(
                _build_synthetic_msbt([("L_OK", b"Ok\x00")], include_aux=True)
            )
        )
        pos = 32
        sc = struct.unpack_from("<H", good_msbt, 14)[0]
        for _ in range(sc):
            tag = good_msbt[pos : pos + 4]
            ssz = struct.unpack_from("<I", good_msbt, pos + 4)[0]
            if tag == b"ATR1":
                struct.pack_into("<I", good_msbt, pos + 4, len(good_msbt) + 64)
                break
            pos += 16 + ((ssz + 15) & ~15)
        oob_zst = zstandard.ZstdCompressor(level=3).compress(bytes(good_msbt))
        ana3 = mmm.analyze_msbt_merge(rel, None, oob_zst, None)
        self.assertEqual(ana3.strategy, "blocked")
        with self.assertRaises(mmm.MsbtBlockError):
            mmm.build_merged_msbt(rel, None, oob_zst, None, {})


if __name__ == "__main__":
    unittest.main()
