"""mod_project.py - Extract, patch, and build FEFW RomFS Mods from structured JSON patches.

Mod project directory layout:
  mod.json                      Manifest (name, version, message_langs, asset_files)
  patches/
    gamedata/<rel>.patch.json   Structured diffs for GameData/*.bin tables
    terrains/<name>.json        Modified/added GameData/Terrains/*.txt JSONs
    msg/<lang>/<name>.json      Text patches for Msg/<lang>/*.msbt.zst
  templates/
    Msg/<lang>/<name>.msbt.zst  Base templates for brand-new MSBT files added by a mod
  assets/
    romfs/<rel_path>            Binary assets (Character, UI, Layout, Sound, Script, etc.)
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
from typing import Any

import gamedata_bin as gb
import msbt

DEFAULT_VANILLA_MSG_MAP = {
    "CNzh": "CNzh",
    "JPja": "JPja",
}


def _row_meta(row: gb.Row) -> dict[str, Any]:
    return {
        "idx": row.idx,
        "kind_flag": row.kind_flag,
        "sub_flag": row.sub_flag,
        "excel_row": row.excel_row,
        "extra_q3": row.extra_q3,
        "in_sheet_tbl": row.in_sheet_tbl,
    }


def _row_from_dict(d: dict[str, Any]) -> gb.Row:
    meta = d.get("meta") or {}
    return gb.Row(
        key=d.get("key", ""),
        idx=int(meta.get("idx", d.get("index", 0))),
        kind_flag=int(meta.get("kind_flag", 1)),
        sub_flag=int(meta.get("sub_flag", 0)),
        excel_row=int(meta.get("excel_row", 0)),
        extra_q3=int(meta.get("extra_q3", 0)),
        values=copy.deepcopy(d.get("values", {})),
        in_sheet_tbl=bool(meta.get("in_sheet_tbl", bool(d.get("key", "")))),
    )


def build_bin_patch(vanilla: gb.BinFile, modded: gb.BinFile) -> dict[str, Any]:
    """Create a lossless patch dict from vanilla -> modded BinFile."""
    patch = gb.diff_bins(vanilla, modded)
    v_tables = {t.name: t for t in vanilla.tables}
    m_tables = {t.name: t for t in modded.tables}

    for tname, tdiff in patch.get("tables", {}).items():
        mt = m_tables[tname]
        vt = v_tables.get(tname)
        if tdiff.get("status") == "added_table":
            tdiff["table"] = _table_to_dict(mt)
            continue
        if "groups" in tdiff:
            mg_map = {g.name: g for g in mt.groups}
            for gname, gd in tdiff["groups"].items():
                if gd.get("status") == "added_group":
                    mg = mg_map[gname]
                    gd["meta"] = {
                        "idx": mg.idx, "sub_flag": mg.sub_flag,
                        "excel_row": mg.excel_row, "extra_q3": mg.extra_q3,
                    }
                    for i, item in enumerate(gd.get("rows", [])):
                        item["meta"] = _row_meta(mg.rows[i])
                elif gd.get("status") != "removed_group":
                    mg = mg_map[gname]
                    for item in gd.get("added", []):
                        item["meta"] = _row_meta(mg.rows[item["index"]])
        else:
            for item in tdiff.get("added", []):
                item["meta"] = _row_meta(mt.rows[item["index"]])
            # Record group-less row meta changes if any
            if vt is not None:
                for item in tdiff.get("modified", []):
                    mr = mt.rows[item["index"]]
                    vr = vt.rows[item["vanilla_index"]]
                    if _row_meta(mr) != _row_meta(vr):
                        item["meta"] = _row_meta(mr)
    return patch


def _table_to_dict(t: gb.Table) -> dict[str, Any]:
    return {
        "name": t.name,
        "version": t.version,
        "kind": t.kind,
        "row_size": t.row_size,
        "fields": [
            {"name": f.name, "unique_name": f.unique_name, "ftype": f.ftype,
             "extra": f.extra, "size": f.size, "offset": f.offset}
            for f in t.fields
        ],
        "rows": [{**gb.row_to_dict(r), "meta": _row_meta(r)} for r in t.rows],
        "groups": [
            {
                "name": g.name, "idx": g.idx, "sub_flag": g.sub_flag,
                "excel_row": g.excel_row, "extra_q3": g.extra_q3,
                "rows": [{**gb.row_to_dict(r), "meta": _row_meta(r)} for r in g.rows],
            }
            for g in t.groups
        ],
    }


def _apply_row_list_patch(rows: list[gb.Row], pdict: dict[str, Any]) -> list[gb.Row]:
    work = list(rows)
    # 1. Modify existing rows by vanilla_index (fallback to key match if vanilla_index omitted)
    by_key: dict[str, int] = {}
    for i, r in enumerate(work):
        if r.key and r.key not in by_key:
            by_key[r.key] = i

    for item in pdict.get("modified", []):
        vi = item.get("vanilla_index")
        if vi is None:
            vi = by_key.get(item.get("key", ""))
        if vi is None or not (0 <= vi < len(work)):
            raise ValueError(f"Cannot locate vanilla row for modification: {item.get('key')}")
        r = copy.deepcopy(work[vi])
        for fname, ch in item.get("changes", {}).items():
            r.values[fname] = copy.deepcopy(ch["to"])
        if "meta" in item:
            m = item["meta"]
            r.idx = int(m.get("idx", r.idx))
            r.kind_flag = int(m.get("kind_flag", r.kind_flag))
            r.sub_flag = int(m.get("sub_flag", r.sub_flag))
            r.excel_row = int(m.get("excel_row", r.excel_row))
            r.extra_q3 = int(m.get("extra_q3", r.extra_q3))
            r.in_sheet_tbl = bool(m.get("in_sheet_tbl", r.in_sheet_tbl))
        work[vi] = r

    # 2. Remove rows (by vanilla index)
    rem_indices = {item["index"] for item in pdict.get("removed", []) if "index" in item}
    rem_keys = {item["key"] for item in pdict.get("removed", []) if "index" not in item and item.get("key")}
    kept = [
        r for i, r in enumerate(work)
        if i not in rem_indices and r.key not in rem_keys
    ]

    # 3. Insert added rows in target index order
    added = sorted(pdict.get("added", []), key=lambda x: x.get("index", len(kept)))
    for item in added:
        new_row = _row_from_dict(item)
        pos = item.get("index")
        if pos is None or pos >= len(kept):
            kept.append(new_row)
        else:
            kept.insert(max(0, pos), new_row)
    return kept


def apply_bin_patch(vanilla: gb.BinFile, patch: dict[str, Any]) -> gb.BinFile:
    """Apply a structured patch dict onto a vanilla BinFile and return a new BinFile."""
    out = copy.deepcopy(vanilla)
    tmap = {t.name: t for t in out.tables}

    for tname, tdiff in patch.get("tables", {}).items():
        if tdiff.get("status") == "added_table":
            td = tdiff["table"]
            fields = [gb.FieldDef(**f) for f in td["fields"]]
            rows = [_row_from_dict(r) for r in td.get("rows", [])]
            groups = [
                gb.Group(
                    name=g["name"], idx=g["idx"], sub_flag=g["sub_flag"],
                    excel_row=g["excel_row"], extra_q3=g["extra_q3"],
                    rows=[_row_from_dict(r) for r in g.get("rows", [])],
                )
                for g in td.get("groups", [])
            ]
            out.tables.append(gb.Table(
                name=td["name"], version=td["version"], kind=td["kind"],
                row_size=td["row_size"], fields=fields, rows=rows, groups=groups,
            ))
            continue

        tbl = tmap.get(tname)
        if tbl is None:
            raise ValueError(f"Target table {tname!r} not found in vanilla bin")

        if "groups" in tdiff:
            gmap = {g.name: g for g in tbl.groups}
            new_groups = list(tbl.groups)
            for gname, gd in tdiff["groups"].items():
                status = gd.get("status")
                if status == "removed_group":
                    new_groups = [g for g in new_groups if g.name != gname]
                elif status == "added_group":
                    gm = gd.get("meta") or {}
                    new_groups.append(gb.Group(
                        name=gname,
                        idx=int(gm.get("idx", len(new_groups))),
                        sub_flag=int(gm.get("sub_flag", 0)),
                        excel_row=int(gm.get("excel_row", 0)),
                        extra_q3=int(gm.get("extra_q3", 0)),
                        rows=[_row_from_dict(r) for r in gd.get("rows", [])],
                    ))
                else:
                    grp = gmap.get(gname)
                    if grp is None:
                        raise ValueError(f"Group {gname!r} not found in table {tname!r}")
                    grp.rows = _apply_row_list_patch(grp.rows, gd)
            tbl.groups = new_groups
        else:
            tbl.rows = _apply_row_list_patch(tbl.rows, tdiff)

    return out


# ---------------------------------------------------------------------------
# Mod project extraction & building
# ---------------------------------------------------------------------------
def _resolve_romfs_root(path: Path) -> Path:
    if (path / "romfs").is_dir():
        return path / "romfs"
    return path


def _find_vanilla_gamedata(vanilla_root: Path) -> Path:
    if (vanilla_root / "GameData").is_dir():
        return vanilla_root / "GameData"
    return vanilla_root


def _find_vanilla_msg_dir(vanilla_root: Path, lang: str) -> Path | None:
    for cand in (
        vanilla_root / "Msg" / lang,
        vanilla_root / lang,
    ):
        if cand.is_dir():
            return cand
    return None


def extract_mod_project(
    vanilla_root: Path,
    mod_root: Path,
    project_dir: Path,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    """Extract a Mod romfs directory into an editable JSON patch + asset project."""
    van_gd = _find_vanilla_gamedata(vanilla_root)
    mod_romfs = _resolve_romfs_root(mod_root)
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True, exist_ok=True)

    gamedata_patches: list[str] = []
    terrain_patches: list[str] = []
    msg_patches: list[str] = []
    asset_files: list[str] = []

    for mod_file in sorted(mod_romfs.rglob("*")):
        if not mod_file.is_file() or mod_file.name == ".DS_Store":
            continue
        rel = mod_file.relative_to(mod_romfs).as_posix()

        # 1. GameData/*.bin -> structured JSON patch
        if rel.startswith("GameData/") and rel.endswith(".bin") and mod_file.name != "Data.bin":
            gd_rel = rel[len("GameData/"):]
            van_file = van_gd / gd_rel
            if van_file.is_file():
                vbf = gb.read_bin(van_file)
                mbf = gb.read_bin(mod_file)
                patch = build_bin_patch(vbf, mbf)
                if patch.get("tables"):
                    out_p = project_dir / "patches" / "gamedata" / f"{gd_rel}.patch.json"
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")
                    gamedata_patches.append(gd_rel)
                continue

        # 2. GameData/Terrains/*.txt -> JSON copy/patch
        if rel.startswith("GameData/Terrains/") and rel.endswith(".txt"):
            t_rel = rel[len("GameData/Terrains/"):]
            out_t = project_dir / "patches" / "terrains" / f"{t_rel}.json"
            out_t.parent.mkdir(parents=True, exist_ok=True)
            out_t.write_text(mod_file.read_text(encoding="utf-8"), encoding="utf-8")
            terrain_patches.append(t_rel)
            continue

        # 3. Msg/<lang>/*.msbt.zst
        if rel.startswith("Msg/") and rel.endswith(".msbt.zst"):
            parts = mod_file.relative_to(mod_romfs / "Msg").parts
            if len(parts) == 2:
                lang, fname = parts
                van_msg_dir = _find_vanilla_msg_dir(vanilla_root, lang)
                van_msg = (van_msg_dir / fname) if van_msg_dir else None
                if van_msg and van_msg.is_file():
                    diff = msbt.diff_msbt(str(van_msg), str(mod_file))
                    if diff:
                        out_m = project_dir / "patches" / "msg" / lang / f"{fname}.json"
                        out_m.parent.mkdir(parents=True, exist_ok=True)
                        out_m.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
                        msg_patches.append(f"{lang}/{fname}")
                    continue
                elif van_msg_dir and van_msg_dir.is_dir():
                    # Brand-new MSBT file in a language that has vanilla baseline:
                    # keep the MSBT as a template and export editable texts JSON
                    tpl_dest = project_dir / "templates" / "Msg" / lang / fname
                    tpl_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(mod_file, tpl_dest)
                    texts = msbt.read(str(mod_file))
                    out_m = project_dir / "patches" / "msg" / lang / f"{fname}.json"
                    out_m.parent.mkdir(parents=True, exist_ok=True)
                    out_m.write_text(json.dumps({
                        "template": f"templates/Msg/{lang}/{fname}",
                        "texts": texts,
                    }, ensure_ascii=False, indent=2), encoding="utf-8")
                    msg_patches.append(f"{lang}/{fname}")
                    continue
                # Language without local vanilla dump (e.g. EUen when only CNzh/JPja are dumped):
                # keep in assets/romfs so rebuild preserves full multi-language support.

        # 4. Binary assets & scripts (Character, UI, Layout, Sound, Script, other Msg langs)
        dest_asset = project_dir / "assets" / "romfs" / rel
        dest_asset.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mod_file, dest_asset)
        asset_files.append(rel)

    manifest = {
        "schema": 1,
        "name": name or mod_root.name,
        "gamedata_patches": gamedata_patches,
        "terrain_patches": terrain_patches,
        "msg_patches": msg_patches,
        "asset_files_count": len(asset_files),
    }
    (project_dir / "mod.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def build_mod(
    vanilla_root: Path,
    project_dir: Path,
    out_romfs_dir: Path,
    *,
    clean: bool = True,
) -> dict[str, int]:
    """Compile a Mod project directory back into a playable romfs/ directory."""
    van_gd = _find_vanilla_gamedata(vanilla_root)
    if clean and out_romfs_dir.exists():
        shutil.rmtree(out_romfs_dir)
    out_romfs_dir.mkdir(parents=True, exist_ok=True)

    counts = {"assets": 0, "gamedata": 0, "terrains": 0, "msg": 0}

    # 1. Copy assets first
    assets_root = project_dir / "assets" / "romfs"
    if assets_root.is_dir():
        for src in sorted(assets_root.rglob("*")):
            if not src.is_file() or src.name == ".DS_Store":
                continue
            rel = src.relative_to(assets_root)
            dest = out_romfs_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            counts["assets"] += 1

    # 2. Apply GameData/*.bin patches
    gd_patch_root = project_dir / "patches" / "gamedata"
    if gd_patch_root.is_dir():
        for pfile in sorted(gd_patch_root.rglob("*.patch.json")):
            gd_rel = pfile.relative_to(gd_patch_root).as_posix()[:-len(".patch.json")]
            van_bin = van_gd / gd_rel
            if not van_bin.is_file():
                raise FileNotFoundError(f"Missing vanilla GameData bin: {van_bin}")
            patch = json.loads(pfile.read_text(encoding="utf-8"))
            patched_bf = apply_bin_patch(gb.read_bin(van_bin), patch)
            dest = out_romfs_dir / "GameData" / gd_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(gb.write_bin(patched_bf))
            counts["gamedata"] += 1

    # 3. Apply Terrains/*.txt patches
    terr_patch_root = project_dir / "patches" / "terrains"
    if terr_patch_root.is_dir():
        for tfile in sorted(terr_patch_root.glob("*.json")):
            t_rel = tfile.name[:-len(".json")]
            dest = out_romfs_dir / "GameData" / "Terrains" / t_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            obj = json.loads(tfile.read_text(encoding="utf-8"))
            dest.write_text(json.dumps(obj, ensure_ascii=False, indent=4), encoding="utf-8")
            counts["terrains"] += 1

    # 4. Apply Msg/<lang>/*.msbt.zst patches
    msg_patch_root = project_dir / "patches" / "msg"
    if msg_patch_root.is_dir():
        for mfile in sorted(msg_patch_root.rglob("*.msbt.zst.json")):
            rel_parts = mfile.relative_to(msg_patch_root).parts
            if len(rel_parts) != 2:
                continue
            lang, json_name = rel_parts
            fname = json_name[:-len(".json")]
            pdata = json.loads(mfile.read_text(encoding="utf-8"))

            if "template" in pdata:
                tpl_path = project_dir / pdata["template"]
                doc = msbt.load_doc(str(tpl_path))
                cur = doc.get_texts()
                for k, v in pdata.get("texts", {}).items():
                    if cur.get(k) != v:
                        doc.set_text(k, v)
                for k in list(cur):
                    if k not in pdata.get("texts", {}):
                        doc.remove_label(k)
            else:
                van_dir = _find_vanilla_msg_dir(vanilla_root, lang)
                if not van_dir or not (van_dir / fname).is_file():
                    raise FileNotFoundError(f"Missing vanilla MSBT for {lang}/{fname}")
                doc = msbt.load_doc(str(van_dir / fname))
                for k in pdata.get("removed", []):
                    doc.remove_label(k)
                for k, v in pdata.get("modified", {}).items():
                    doc.set_text(k, v)
                for k, v in pdata.get("added", {}).items():
                    doc.set_text(k, v)

            dest = out_romfs_dir / "Msg" / lang / fname
            dest.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(doc, str(dest))
            counts["msg"] += 1

    return counts
