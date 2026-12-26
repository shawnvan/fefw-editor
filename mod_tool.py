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
import sys
from typing import Any

import gamedata_bin as gb
from gamedata_verify import _RAW_VERSIONS, _raw_cstr_in_pool, verify_raw_bin_bytes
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
