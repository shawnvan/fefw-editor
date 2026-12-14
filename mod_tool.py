"""mod_tool.py - CLI for inspecting, diffing, extracting, and building FEFW RomFS mods.

Usage:
  python mod_tool.py diff <vanilla_gamedata_dir> <mod_gamedata_dir> [--out <diff_dir>]
  python mod_tool.py inspect <bin_file> [--table <name>] [--key <row_or_group_key>]
  python mod_tool.py verify <bin_or_dir>...
  python mod_tool.py extract <vanilla_root> <mod_dir> <project_dir> [--name <mod_name>]
  python mod_tool.py build <vanilla_root> <project_dir> <out_romfs_dir>
  python mod_tool.py map-list <vanilla_root> [--search <text>]
  python mod_tool.py map-preset <vanilla_root> <out_romfs_dir> [--stages SC11_07,...] [--level-delta N] [--stat-add N] [--stat-scale F] [--drop-mode none|first|all] [--add-drop IID_...]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
from typing import Any

import gamedata_bin as gb
import item_config as ic
import map_config as mc
import mod_project as mp


def _summarize_table_diff(tdiff: dict[str, Any]) -> str:
    if tdiff.get("status") == "added_table":
        return "added table"
    if "groups" in tdiff:
        added_g = sum(1 for g in tdiff["groups"].values() if g.get("status") == "added_group")
        rem_g = sum(1 for g in tdiff["groups"].values() if g.get("status") == "removed_group")
        mod_g = len(tdiff["groups"]) - added_g - rem_g
        parts = []
        if added_g:
            parts.append(f"+{added_g} groups")
        if rem_g:
            parts.append(f"-{rem_g} groups")
        if mod_g:
            parts.append(f"~{mod_g} groups")
        return ", ".join(parts)
    parts = []
    if "added" in tdiff:
        parts.append(f"+{len(tdiff['added'])} rows")
    if "removed" in tdiff:
        parts.append(f"-{len(tdiff['removed'])} rows")
    if "modified" in tdiff:
        parts.append(f"~{len(tdiff['modified'])} rows")
    return ", ".join(parts)


def cmd_diff(args: argparse.Namespace) -> int:
    van_dir: Path = mp._find_vanilla_gamedata(args.vanilla_dir)
    mod_dir: Path = mp.resolve_mod_gamedata_dir(args.mod_dir)
    out_dir: Path | None = args.out
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {}
    mod_bins = sorted(p for p in mod_dir.rglob("*.bin") if p.name != "Data.bin")
    for mod_path in mod_bins:
        rel = mod_path.relative_to(mod_dir).as_posix()
        van_path = van_dir / rel
        if not van_path.is_file():
            print(f"[NEW] {rel}")
            summary[rel] = {"status": "new_file"}
            continue
        van_bf = gb.read_bin(van_path)
        mod_bf = gb.read_bin(mod_path)
        diff = gb.diff_bins(van_bf, mod_bf)
        tables = diff["tables"]
        if not tables:
            print(f"[SAME] {rel}")
            continue
        desc = "; ".join(f"{t}: {_summarize_table_diff(td)}" for t, td in tables.items())
        print(f"[DIFF] {rel} -> {desc}")
        summary[rel] = {t: _summarize_table_diff(td) for t, td in tables.items()}
        if out_dir is not None:
            dest = out_dir / (rel + ".diff.json")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")

    if out_dir is not None:
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Wrote diffs -> {out_dir}")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    bf = gb.read_bin(args.bin_file)
    out: dict[str, Any] = {"tables": []}
    for t in bf.tables:
        if args.table and t.name != args.table:
            continue
        if t.kind == 1:
            rows = [
                gb.row_to_dict(r) for r in t.rows
                if not args.key or r.key == args.key
            ]
            out["tables"].append({
                "name": t.name, "kind": t.kind, "version": hex(t.version),
                "row_count": len(t.rows), "matched": len(rows), "rows": rows[:args.limit],
            })
        else:
            groups = []
            for g in t.groups:
                if args.key and g.name != args.key:
                    continue
                groups.append({
                    "name": g.name,
                    "row_count": len(g.rows),
                    "rows": [gb.row_to_dict(r) for r in g.rows[:args.limit]],
                })
            out["tables"].append({
                "name": t.name, "kind": t.kind, "version": hex(t.version),
                "group_count": len(t.groups), "groups": groups[:args.limit],
            })
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


_RAW_VERSIONS = (0x20220209, 0x20251201)


def _raw_cstr_in_pool(raw: bytes, ptr: int, str_pool_start: int, *, context: str) -> str:
    if ptr == 0:
        return ""
    abs_pos = 32 + ptr
    if abs_pos < str_pool_start or abs_pos >= len(raw):
        raise ValueError(f"{context}: string pointer 0x{ptr:x} outside string pool [0x{str_pool_start:x}, 0x{len(raw):x})")
    end = raw.find(b"\x00", abs_pos)
    if end < 0:
        raise ValueError(f"{context}: unterminated string at 0x{abs_pos:x}")
    return raw[abs_pos:end].decode("utf-8", "replace")


def verify_raw_bin_bytes(raw: bytes) -> dict[str, Any]:
    """Independently parse and validate raw GameData .bin bytes without gamedata_bin.

    Verifies container bounds, relocation table integrity, sheet directory consistency,
    and every `ref` field pointer (must be relocated and land on an exact same-table row start).
    """
    if len(raw) < 32:
        raise ValueError(f"File too small ({len(raw)} bytes) for GameData bin")
    file_size, data_size, ptr_cnt, sheet_cnt = struct.unpack_from("<4I", raw, 0)
    if file_size != len(raw):
        raise ValueError(f"Header file_size {file_size} != actual {len(raw)}")
    data_end = 32 + data_size
    ptr_end = data_end + ptr_cnt * 8
    sheet_end = ptr_end + sheet_cnt * 8
    if not (32 < data_end <= ptr_end <= sheet_end <= len(raw)):
        raise ValueError(
            f"Invalid section bounds: data_end={data_end}, ptr_end={ptr_end}, sheet_end={sheet_end}, len={len(raw)}"
        )

    relocs = struct.unpack_from(f"<{ptr_cnt}Q", raw, data_end) if ptr_cnt else ()
    reloc_set = set(relocs)
    if len(reloc_set) != len(relocs):
        raise ValueError("Duplicate relocation offset in pointer table")
    for off in relocs:
        if off % 8 != 0 or off + 8 > data_size:
            raise ValueError(f"Invalid relocation source offset 0x{off:x} (data_size=0x{data_size:x})")
        target = struct.unpack_from("<Q", raw, 32 + off)[0]
        abs_target = 32 + target
        if not (32 <= abs_target < data_end or sheet_end <= abs_target < len(raw)):
            raise ValueError(
                f"Relocation at 0x{off:x} target 0x{abs_target:x} outside data/string regions"
            )

    table_metas: list[tuple[int, int, int, str, int, int, int, int]] = []
    seen_sheet_doffs: set[int] = set()
    for s in range(sheet_cnt):
        doff, soff = struct.unpack_from("<II", raw, ptr_end + s * 8)
        if doff in seen_sheet_doffs:
            raise ValueError(f"Duplicate sheet directory entry at data offset 0x{doff:x}")
        seen_sheet_doffs.add(doff)
        if doff + 48 > data_size or sheet_end + soff >= len(raw):
            raise ValueError(f"Sheet directory entry {s} out of bounds (doff=0x{doff:x}, soff=0x{soff:x})")
        s_end = raw.find(b"\x00", sheet_end + soff)
        if s_end < 0:
            raise ValueError(f"Unterminated sheet directory name at index {s}")
        sheet_name = raw[sheet_end + soff:s_end].decode("utf-8", "replace")
        rec_name_ptr = struct.unpack_from("<Q", raw, 32 + doff + 8)[0]
        rec_name = _raw_cstr_in_pool(raw, rec_name_ptr, sheet_end, context=f"sheet[{s}]")
        if rec_name != sheet_name:
            raise ValueError(f"Sheet directory entry {s} name mismatch: dir={sheet_name!r} != record={rec_name!r}")

        if doff < 32:
            continue
        q4, q5 = struct.unpack_from("<QQ", raw, 32 + doff + 32)
        if q4 == doff - 32 and q4 + 32 <= data_size:
            kv, tname_ptr, row_size, field_cnt, fields_ptr = struct.unpack_from("<QQIIQ", raw, 32 + q4)
            kind = kv >> 32
            ver = kv & 0xFFFFFFFF
            if kind in (1, 2) and ver in _RAW_VERSIONS:
                tname = _raw_cstr_in_pool(raw, tname_ptr, sheet_end, context=f"table_desc@0x{q4:x}")
                table_metas.append((doff, ver, kind, tname, row_size, field_cnt, fields_ptr, q5))

    table_metas.sort(key=lambda x: x[0])
    tables_summary: dict[str, Any] = {}
    for doff, ver, kind, tname, row_size, field_cnt, fields_ptr, rows_ptr in table_metas:
        if fields_ptr + field_cnt * 32 > data_size:
            raise ValueError(f"Table {tname!r} field descriptors out of bounds")
        seen_names: set[str] = set()
        ref_fields: list[tuple[str, int, int]] = []
        min_field_off: int | None = None
        for k in range(field_cnt):
            np_, tp, _extra, fsz, foff = struct.unpack_from("<QQQII", raw, 32 + fields_ptr + k * 32)
            fname = _raw_cstr_in_pool(raw, np_, sheet_end, context=f"{tname}.field[{k}].name")
            ftype = _raw_cstr_in_pool(raw, tp, sheet_end, context=f"{tname}.field[{k}].type")
            if foff + fsz > row_size:
                raise ValueError(f"Table {tname!r} field {fname!r} exceeds row_size {row_size}")
            if min_field_off is None or foff < min_field_off:
                min_field_off = foff
            uname = fname
            occ = 2
            while uname in seen_names:
                uname = f"{fname}#{occ}"
                occ += 1
            seen_names.add(uname)
            if ftype == "ref":
                if fsz != 8:
                    raise ValueError(f"Table {tname!r} ref field {uname!r} has unexpected size {fsz}")
                ref_fields.append((uname, foff, fsz))
        has_row_header = (min_field_off is None) or (min_field_off >= 32)

        count = struct.unpack_from("<H", raw, 32 + doff + 18)[0]
        refs_map: dict[tuple[str, str], str] = {}
        ref_counts: dict[str, int] = {uname: 0 for uname, _, _ in ref_fields}
        row_count = 0
        group_count = 0

        if kind == 1:
            row_count = count
            if count > 0 and rows_ptr + count * row_size > data_size:
                raise ValueError(f"Table {tname!r} rows out of bounds")
            valid_row_starts: dict[int, str] = {}
            for r in range(count):
                roff = rows_ptr + r * row_size
                if has_row_header:
                    kp = struct.unpack_from("<Q", raw, 32 + roff + 8)[0]
                    rkey = _raw_cstr_in_pool(raw, kp, sheet_end, context=f"{tname}.row[{r}].key")
                else:
                    rkey = ""
                valid_row_starts[roff] = rkey
            for r in range(count):
                roff = rows_ptr + r * row_size
                rkey = valid_row_starts[roff]
                for uname, foff, _fsz in ref_fields:
                    field_doff = roff + foff
                    raw_ptr = struct.unpack_from("<Q", raw, 32 + field_doff)[0]
                    if raw_ptr == 0:
                        if field_doff in reloc_set:
                            raise ValueError(
                                f"Table {tname!r} row {rkey!r} field {uname!r} has null ref registered in relocs"
                            )
                        continue
                    if field_doff not in reloc_set:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} non-zero ref 0x{raw_ptr:x} missing relocation"
                        )
                    if raw_ptr not in valid_row_starts:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} is not a same-table row start"
                        )
                    target_key = valid_row_starts[raw_ptr]
                    if not target_key:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} targets empty-key row"
                        )
                    refs_map[(rkey or f"#{r}", uname)] = target_key
                    ref_counts[uname] += 1
        else:
            group_count = count
            ghdr_sz = 48 if ver == 0x20251201 else 40
            if count > 0 and rows_ptr + count * ghdr_sz > data_size:
                raise ValueError(f"Table {tname!r} group headers out of bounds")
            valid_row_starts = {}
            group_spans: list[tuple[str, int, int]] = []
            for g in range(count):
                goff = rows_ptr + g * ghdr_sz
                gname_ptr = struct.unpack_from("<Q", raw, 32 + goff + 8)[0]
                gname = _raw_cstr_in_pool(raw, gname_ptr, sheet_end, context=f"{tname}.group[{g}].name")
                sub_cnt = struct.unpack_from("<H", raw, 32 + goff + 18)[0]
                sub_ptr = struct.unpack_from("<Q", raw, 32 + goff + 32)[0]
                row_count += sub_cnt
                if sub_cnt > 0:
                    if sub_ptr == 0 or sub_ptr + sub_cnt * row_size > data_size:
                        raise ValueError(f"Table {tname!r} group {gname!r} rows out of bounds")
                    group_spans.append((gname, sub_ptr, sub_cnt))
                    for r in range(sub_cnt):
                        roff = sub_ptr + r * row_size
                        if has_row_header:
                            kp = struct.unpack_from("<Q", raw, 32 + roff + 8)[0]
                            valid_row_starts[roff] = _raw_cstr_in_pool(
                                raw, kp, sheet_end, context=f"{tname}.{gname}[{r}].key"
                            )
                        else:
                            valid_row_starts[roff] = ""
            if ref_fields:
                for gname, sub_ptr, sub_cnt in group_spans:
                    for r in range(sub_cnt):
                        roff = sub_ptr + r * row_size
                        rkey = valid_row_starts[roff]
                        for uname, foff, _fsz in ref_fields:
                            field_doff = roff + foff
                            raw_ptr = struct.unpack_from("<Q", raw, 32 + field_doff)[0]
                            if raw_ptr == 0:
                                if field_doff in reloc_set:
                                    raise ValueError(
                                        f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} null ref in relocs"
                                    )
                                continue
                            if field_doff not in reloc_set:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref missing relocation"
                                )
                            if raw_ptr not in valid_row_starts:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} invalid"
                                )
                            target_key = valid_row_starts[raw_ptr]
                            if not target_key:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref targets empty key"
                                )
                            refs_map[(f"{gname}:{rkey or f'#{r}'}", uname)] = target_key
                            ref_counts[uname] += 1

        tables_summary[tname] = {
            "kind": kind,
            "version": ver,
            "row_size": row_size,
            "field_count": field_cnt,
            "row_count": row_count,
            "group_count": group_count,
            "refs": refs_map,
            "ref_counts": ref_counts,
        }

    return {
        "file_size": file_size,
        "data_size": data_size,
        "ptr_cnt": ptr_cnt,
        "sheet_cnt": sheet_cnt,
        "tables": tables_summary,
    }


def compare_raw_bin_structure(orig_raw: bytes, candidate_raw: bytes) -> list[str]:
    """Independently validate two raw .bin blobs and report structural or ref mismatches."""
    errors: list[str] = []
    try:
        m1 = verify_raw_bin_bytes(orig_raw)
    except Exception as exc:
        return [f"original raw validation failed: {exc}"]
    try:
        m2 = verify_raw_bin_bytes(candidate_raw)
    except Exception as exc:
        return [f"candidate raw validation failed: {exc}"]

    t1 = m1["tables"]
    t2 = m2["tables"]
    if list(t1.keys()) != list(t2.keys()):
        errors.append(f"table list mismatch: orig={list(t1.keys())} vs candidate={list(t2.keys())}")
        return errors

    for tname in t1:
        a, b = t1[tname], t2[tname]
        for attr in ("kind", "version", "row_size", "field_count", "row_count", "group_count"):
            if a[attr] != b[attr]:
                errors.append(f"table {tname!r} {attr} mismatch: orig={a[attr]} vs candidate={b[attr]}")
        if a["refs"] != b["refs"]:
            missing = sorted(set(a["refs"]) - set(b["refs"]))
            extra = sorted(set(b["refs"]) - set(a["refs"]))
            changed = sorted(
                k for k in (set(a["refs"]) & set(b["refs"])) if a["refs"][k] != b["refs"][k]
            )
            errors.append(
                f"table {tname!r} raw ref mismatch "
                f"(orig_counts={a['ref_counts']} vs candidate_counts={b['ref_counts']}, "
                f"missing={len(missing)}, extra={len(extra)}, changed={len(changed)})"
            )
    return errors


def verify_bin_bytes(orig_raw: bytes, *, raw_only: bool = False) -> list[str]:
    """Run raw binary validation and (unless raw_only) full roundtrip + raw comparison."""
    errors: list[str] = []
    try:
        verify_raw_bin_bytes(orig_raw)
    except Exception as exc:
        return [f"raw binary check failed: {exc}"]
    if raw_only:
        return []
    try:
        bf1 = gb.read_bin(orig_raw)
        rt_raw = gb.write_bin(bf1)
        bf2 = gb.read_bin(rt_raw)
    except Exception as exc:
        return [f"gamedata_bin roundtrip exception: {exc}"]
    diff = gb.diff_bins(bf1, bf2)
    if diff["tables"] or len(bf1.tables) != len(bf2.tables):
        errors.append(f"semantic diff non-empty: tables={list(diff['tables'].keys())}")
    errors.extend(compare_raw_bin_structure(orig_raw, rt_raw))
    return errors


def cmd_verify(args: argparse.Namespace) -> int:
    targets: list[Path] = []
    for p in args.paths:
        if p.is_file():
            targets.append(p)
        elif p.is_dir():
            targets.extend(sorted(f for f in p.rglob("*.bin") if f.name != "Data.bin"))
    failed = 0
    raw_only = bool(getattr(args, "raw_only", False))
    for p in targets:
        errs = verify_bin_bytes(p.read_bytes(), raw_only=raw_only)
        if errs:
            failed += 1
            print(f"FAIL: {p}")
            for err in errs:
                print(f"  - {err}")
    print(f"Verified {len(targets) - failed} / {len(targets)} .bin files (failed={failed})")
    return 1 if failed else 0


def cmd_extract(args: argparse.Namespace) -> int:
    manifest = mp.extract_mod_project(
        args.vanilla_root, args.mod_dir, args.project_dir, name=args.name
    )
    print(
        f"Extracted mod project '{manifest['name']}' -> {args.project_dir} "
        f"(gamedata={len(manifest['gamedata_patches'])}, "
        f"terrains={len(manifest['terrain_patches'])}, "
        f"msg={len(manifest['msg_patches'])}, "
        f"assets={manifest['asset_files_count']})"
    )
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    counts = mp.build_mod(
        args.vanilla_root, args.project_dir, args.out_romfs_dir, clean=not args.no_clean
    )
    print(
        f"Built romfs mod -> {args.out_romfs_dir} "
        f"(gamedata={counts['gamedata']}, terrains={counts['terrains']}, "
        f"msg={counts['msg']}, assets={counts['assets']})"
    )
    return 0


def cmd_map_list(args: argparse.Namespace) -> int:
    sess = mc.MapConfigSession(args.vanilla_root)
    q = (args.search or "").strip().lower()
    for st in sess.stages():
        if q and q not in f"{st.stage_id} {st.title} {st.dispos_name} {st.terrain_name}".lower():
            continue
        en_cnt = sess.stage_enemy_count(st)
        sub_c, base_c = sess.stage_chests(st)
        print(
            f"{st.stage_id:10s} | {st.title:20s} | dispos={st.dispos_name:15s} "
            f"| terr={st.terrain_name:6s} | enemies={en_cnt:2d} | chests={len(sub_c)+len(base_c)}"
        )
    return 0


def cmd_map_preset(args: argparse.Namespace) -> int:
    sess = mc.MapConfigSession(args.vanilla_root, args.base_mod)
    stage_ids = [s.strip() for s in args.stages.split(",") if s.strip()] if args.stages else None
    report = sess.apply_preset(
        stage_ids,
        level_delta=args.level_delta,
        stat_add=args.stat_add,
        stat_scale=args.stat_scale,
        drop_mode=args.drop_mode,
        add_drop_item=args.add_drop,
    )
    if args.project_out:
        manifest = sess.export_project(args.project_out)
        print(f"Exported project -> {args.project_out} ({manifest['gamedata_patches']})")
    counts = sess.export_romfs(args.out_romfs_dir)
    print(f"Preset report={report}, exported romfs={counts} -> {args.out_romfs_dir}")
    return 0


def cmd_item_list(args: argparse.Namespace) -> int:
    mod_root = args.mod if args.mod is not None else ic.default_mod_dir()
    sess = ic.ItemConfigSession(args.vanilla_root, mod_root)
    q = (args.search or "").strip().lower()
    shown = 0
    for idx, row in enumerate(sess.items_table().rows):
        st = sess.row_status(idx)
        if args.only_mod and st.origin_status == "vanilla":
            continue
        if q and q not in f"{row.key} {st.zh_name} {st.kind_label}".lower():
            continue
        print(
            f"[{idx:4d}] {st.origin_status:12s} | {st.kind_label:10s} | "
            f"{st.zh_name or '-':16s} | {row.key}"
        )
        shown += 1
        if args.limit > 0 and shown >= args.limit:
            break
    print(f"Shown {shown} items (total={len(sess.items_table().rows)})")
    return 0


def cmd_item_show(args: argparse.Namespace) -> int:
    mod_root = args.mod if args.mod is not None else ic.default_mod_dir()
    sess = ic.ItemConfigSession(args.vanilla_root, mod_root)
    row = sess.find_item_row(args.iid)
    if row is None:
        print(f"Item not found: {args.iid}", file=sys.stderr)
        return 1
    linked = sess.linked_entity_info(row)
    if linked.get("legion"):
        lrow = linked["legion"]["row"]
        linked["legion"] = {
            "lid": linked["legion"]["lid"],
            "name": linked["legion"]["name"],
            "help": linked["legion"]["help"],
            "data": gb.row_to_dict(lrow),
            "gambit": linked["legion"]["gambit"],
            "extra_skills": linked["legion"]["extra_skills"],
        }
    out = {
        "key": row.key,
        "zh_name": sess.item_name(row.key),
        "help_preview": sess.item_help_preview(row),
        "references": sess.find_item_references(row.key),
        "linked_entity": linked,
        "data": gb.row_to_dict(row),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_diff = sub.add_parser("diff", help="Diff mod GameData/*.bin against vanilla GameData/")
    p_diff.add_argument("vanilla_dir", type=Path)
    p_diff.add_argument("mod_dir", type=Path)
    p_diff.add_argument("--out", type=Path, default=None)
    p_diff.set_defaults(func=cmd_diff)

    p_insp = sub.add_parser("inspect", help="Inspect tables/rows inside a .bin file")
    p_insp.add_argument("bin_file", type=Path)
    p_insp.add_argument("--table", default="")
    p_insp.add_argument("--key", default="")
    p_insp.add_argument("--limit", type=int, default=20)
    p_insp.set_defaults(func=cmd_inspect)

    p_ver = sub.add_parser("verify", help="Verify raw binary structure and read -> write -> read round-trip")
    p_ver.add_argument("paths", nargs="+", type=Path)
    p_ver.add_argument("--raw-only", action="store_true", help="Only run independent raw binary validation without re-serializing")
    p_ver.set_defaults(func=cmd_verify)

    p_ext = sub.add_parser("extract", help="Extract an existing mod into an editable patch project")
    p_ext.add_argument("vanilla_root", type=Path)
    p_ext.add_argument("mod_dir", type=Path)
    p_ext.add_argument("project_dir", type=Path)
    p_ext.add_argument("--name", default=None)
    p_ext.set_defaults(func=cmd_extract)

    p_bld = sub.add_parser("build", help="Build a playable romfs/ mod from a patch project")
    p_bld.add_argument("vanilla_root", type=Path)
    p_bld.add_argument("project_dir", type=Path)
    p_bld.add_argument("out_romfs_dir", type=Path)
    p_bld.add_argument("--no-clean", action="store_true")
    p_bld.set_defaults(func=cmd_build)

    p_ml = sub.add_parser("map-list", help="List stages, enemies, and chest counts")
    p_ml.add_argument("vanilla_root", type=Path)
    p_ml.add_argument("--search", default="")
    p_ml.set_defaults(func=cmd_map_list)

    p_mp = sub.add_parser("map-preset", help="Apply batch enemy/drop preset and export romfs mod")
    p_mp.add_argument("vanilla_root", type=Path)
    p_mp.add_argument("out_romfs_dir", type=Path)
    p_mp.add_argument("--base-mod", type=Path, default=None)
    p_mp.add_argument("--stages", default="", help="Comma-separated stage IDs (empty = all)")
    p_mp.add_argument("--level-delta", type=int, default=0)
    p_mp.add_argument("--stat-add", type=int, default=0)
    p_mp.add_argument("--stat-scale", type=float, default=1.0)
    p_mp.add_argument("--drop-mode", choices=("none", "first", "all"), default="none")
    p_mp.add_argument("--add-drop", default="")
    p_mp.add_argument("--project-out", type=Path, default=None)
    p_mp.set_defaults(func=cmd_map_preset)

    p_il = sub.add_parser("item-list", help="List Item.bin entries with localized names")
    p_il.add_argument("vanilla_root", type=Path)
    p_il.add_argument("--mod", type=Path, default=None)
    p_il.add_argument("--search", default="")
    p_il.add_argument("--only-mod", action="store_true")
    p_il.add_argument("--limit", type=int, default=50)
    p_il.set_defaults(func=cmd_item_list)

    p_is = sub.add_parser("item-show", help="Show full Item.bin entry, help text, and references")
    p_is.add_argument("vanilla_root", type=Path)
    p_is.add_argument("iid")
    p_is.add_argument("--mod", type=Path, default=None)
    p_is.set_defaults(func=cmd_item_show)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
