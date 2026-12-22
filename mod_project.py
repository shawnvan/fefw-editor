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
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Iterator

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
def _find_child_dir_ci(parent: Path, name: str) -> Path | None:
    """Return a direct child directory matching `name` (ASCII case-insensitive)."""
    if not parent.is_dir():
        return None
    target = name.lower()
    fallback: Path | None = None
    for child in sorted(parent.iterdir()):
        if not child.is_dir():
            continue
        if child.name == name:
            return child
        if fallback is None and child.name.lower() == target:
            fallback = child
    return fallback


def is_macos_metadata(name: str) -> bool:
    """Return True for macOS Finder / AppleDouble metadata files."""
    return name == ".DS_Store" or name.startswith("._")


def resolve_mod_data_root(path: Path) -> Path:
    """Resolve a mod folder (romfs/, g0-data/, GameData/, or single-mod pack) to its data root."""
    for folder in ("romfs", "g0-data"):
        child = _find_child_dir_ci(path, folder)
        if child is not None:
            return child
    if _find_child_dir_ci(path, "GameData") is not None or _find_child_dir_ci(path, "Msg") is not None:
        return path
    if path.name.lower() == "gamedata":
        return path.parent
    mods_sub = _find_child_dir_ci(path, "mods")
    if mods_sub is not None:
        candidates = []
        for sub in sorted(mods_sub.iterdir()):
            if not sub.is_dir() or sub.name.startswith((".", "-", "_")):
                continue
            if _find_child_dir_ci(sub, "romfs") is not None or _find_child_dir_ci(sub, "g0-data") is not None:
                candidates.append(sub)
        if len(candidates) == 1:
            return resolve_mod_data_root(candidates[0])
    return path


def resolve_mod_gamedata_dir(path: Path) -> Path:
    """Resolve a mod directory of any supported layout to its GameData directory."""
    data_root = resolve_mod_data_root(path)
    gd = _find_child_dir_ci(data_root, "GameData")
    if gd is not None:
        return gd
    return data_root


def _resolve_romfs_root(path: Path) -> Path:
    return resolve_mod_data_root(path)


def _find_vanilla_gamedata(vanilla_root: Path) -> Path:
    romfs = _find_child_dir_ci(vanilla_root, "romfs")
    if romfs is not None:
        gd = _find_child_dir_ci(romfs, "GameData")
        if gd is not None:
            return gd
    gd = _find_child_dir_ci(vanilla_root, "GameData")
    if gd is not None:
        return gd
    return vanilla_root


def _find_vanilla_msg_dir(vanilla_root: Path, lang: str) -> Path | None:
    for cand in (
        vanilla_root / "romfs" / "Msg" / lang,
        vanilla_root / "Msg" / lang,
        vanilla_root / lang,
    ):
        if cand.is_dir():
            return cand
    return None


def _replace_dir_contents_preserving_root(target_dir: Path, stage_dir: Path) -> None:
    """Replace all entries inside target_dir from stage_dir without changing target_dir's inode."""
    local_stage = Path(tempfile.mkdtemp(dir=target_dir.parent, prefix=f".{target_dir.name}.stg-"))
    backup_dir = Path(tempfile.mkdtemp(dir=target_dir.parent, prefix=f".{target_dir.name}.bak-"))
    moved_old: list[str] = []
    moved_new: list[str] = []
    keep_backup = False
    try:
        for item in stage_dir.iterdir():
            dest = local_stage / item.name
            if item.is_dir():
                shutil.copytree(item, dest, symlinks=True)
            else:
                shutil.copy2(item, dest, follow_symlinks=False)

        for existing in list(target_dir.iterdir()):
            os.replace(existing, backup_dir / existing.name)
            moved_old.append(existing.name)

        for staged in list(local_stage.iterdir()):
            os.replace(staged, target_dir / staged.name)
            moved_new.append(staged.name)
    except BaseException as commit_exc:
        keep_backup = True
        rollback_errors: list[str] = []
        for name in reversed(moved_new):
            p = target_dir / name
            try:
                if p.is_symlink() or p.is_file():
                    p.unlink(missing_ok=True)
                elif p.is_dir():
                    shutil.rmtree(p)
            except BaseException as rb_exc:
                rollback_errors.append(f"清理已写入项 {name} 失败: {rb_exc}")

        restored_all = True
        for name in reversed(moved_old):
            bak_p = backup_dir / name
            if bak_p.exists() or bak_p.is_symlink():
                try:
                    os.replace(bak_p, target_dir / name)
                except BaseException as rb_exc:
                    restored_all = False
                    rollback_errors.append(f"恢复 {name} 失败: {rb_exc}")

        if rollback_errors or not restored_all:
            raise RuntimeError(
                f"更新工程目录失败 ({commit_exc})，回滚未完全成功；"
                f"原工程备份已保留在: {backup_dir}；详情: {'; '.join(rollback_errors)}"
            ) from commit_exc
        keep_backup = False
        raise
    finally:
        shutil.rmtree(local_stage, ignore_errors=True)
        if not keep_backup:
            shutil.rmtree(backup_dir, ignore_errors=True)


def extract_mod_project(
    vanilla_root: Path,
    mod_root: Path,
    project_dir: Path,
    *,
    name: str | None = None,
    lock_timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Extract a Mod romfs directory into an editable JSON patch + asset project."""
    van_gd = _find_vanilla_gamedata(vanilla_root)
    mod_romfs = _resolve_romfs_root(mod_root)

    with tempfile.TemporaryDirectory(prefix="fefw-extract-") as tmp_stage:
        stage_dir = Path(tmp_stage)
        gamedata_patches: list[str] = []
        terrain_patches: list[str] = []
        msg_patches: list[str] = []
        asset_files: list[str] = []

        for mod_file in sorted(mod_romfs.rglob("*")):
            if not mod_file.is_file() or is_macos_metadata(mod_file.name):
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
                        out_p = stage_dir / "patches" / "gamedata" / f"{gd_rel}.patch.json"
                        out_p.parent.mkdir(parents=True, exist_ok=True)
                        out_p.write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")
                        gamedata_patches.append(gd_rel)
                    continue

            # 2. GameData/Terrains/*.txt -> JSON copy/patch
            if rel.startswith("GameData/Terrains/") and rel.endswith(".txt"):
                t_rel = rel[len("GameData/Terrains/"):]
                out_t = stage_dir / "patches" / "terrains" / f"{t_rel}.json"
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
                        is_arg_msbt = fname in ("Item.msbt.zst", "Skill.msbt.zst")
                        diff = msbt.diff_msbt(
                            str(van_msg),
                            str(mod_file),
                            preserve_args=is_arg_msbt,
                            replace_tilde=is_arg_msbt,
                        )
                        if diff:
                            out_m = stage_dir / "patches" / "msg" / lang / f"{fname}.json"
                            out_m.parent.mkdir(parents=True, exist_ok=True)
                            out_m.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
                            msg_patches.append(f"{lang}/{fname}")
                        continue
                    elif van_msg_dir and van_msg_dir.is_dir():
                        # Brand-new MSBT file in a language that has vanilla baseline:
                        # keep the MSBT as a template and export editable texts JSON
                        tpl_dest = stage_dir / "templates" / "Msg" / lang / fname
                        tpl_dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(mod_file, tpl_dest)
                        tpl_payload: dict[str, Any] = {"template": f"templates/Msg/{lang}/{fname}"}
                        if fname in ("Item.msbt.zst", "Skill.msbt.zst"):
                            texts, tpl_arg_labels, tpl_arg_segs = msbt.read_doc_arg_data(
                                msbt.load_doc(str(mod_file)), replace_tilde=True,
                            )
                            tpl_payload["arg_labels"] = sorted(tpl_arg_labels)
                            tpl_payload["arg_segments"] = {
                                k: tpl_arg_segs[k] for k in sorted(tpl_arg_labels) if k in tpl_arg_segs
                            }
                            tpl_payload["texts"] = texts
                        else:
                            tpl_payload["texts"] = msbt.read(str(mod_file))
                        out_m = stage_dir / "patches" / "msg" / lang / f"{fname}.json"
                        out_m.parent.mkdir(parents=True, exist_ok=True)
                        out_m.write_text(json.dumps(tpl_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                        msg_patches.append(f"{lang}/{fname}")
                        continue
                    # Language without local vanilla dump (e.g. EUen when only CNzh/JPja are dumped):
                    # keep in assets/romfs so rebuild preserves full multi-language support.

            # 4. Binary assets & scripts (Character, UI, Layout, Sound, Script, other Msg langs)
            dest_asset = stage_dir / "assets" / "romfs" / rel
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
        (stage_dir / "mod.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        project_dir.mkdir(parents=True, exist_ok=True)
        with project_export_lock(project_dir, timeout_sec=lock_timeout_sec):
            _replace_dir_contents_preserving_root(project_dir, stage_dir)

    return manifest


def _read_project_snapshot(project_dir: Path) -> dict[str, Any]:
    """Read assets, patches, and MSBT templates under lock for a consistent build snapshot."""
    assets: list[tuple[Path, bytes]] = []
    assets_root = project_dir / "assets" / "romfs"
    if assets_root.is_dir():
        for src in sorted(assets_root.rglob("*")):
            if not src.is_file() or is_macos_metadata(src.name):
                continue
            assets.append((src.relative_to(assets_root), src.read_bytes()))

    gamedata_patches: list[tuple[str, dict[str, Any]]] = []
    gd_patch_root = project_dir / "patches" / "gamedata"
    if gd_patch_root.is_dir():
        for pfile in sorted(gd_patch_root.rglob("*.patch.json")):
            gd_rel = pfile.relative_to(gd_patch_root).as_posix()[:-len(".patch.json")]
            gamedata_patches.append((gd_rel, json.loads(pfile.read_text(encoding="utf-8"))))

    terrain_patches: list[tuple[str, Any]] = []
    terr_patch_root = project_dir / "patches" / "terrains"
    if terr_patch_root.is_dir():
        for tfile in sorted(terr_patch_root.glob("*.json")):
            t_rel = tfile.name[:-len(".json")]
            terrain_patches.append((t_rel, json.loads(tfile.read_text(encoding="utf-8"))))

    msg_patches: list[tuple[str, str, dict[str, Any], bytes | None, str | None]] = []
    msg_patch_root = project_dir / "patches" / "msg"
    if msg_patch_root.is_dir():
        for mfile in sorted(msg_patch_root.rglob("*.msbt.zst.json")):
            rel_parts = mfile.relative_to(msg_patch_root).parts
            if len(rel_parts) != 2:
                continue
            lang, json_name = rel_parts
            fname = json_name[:-len(".json")]
            pdata = json.loads(mfile.read_text(encoding="utf-8"))
            tpl_bytes: bytes | None = None
            tpl_rel: str | None = None
            if "template" in pdata:
                tpl_rel = str(pdata["template"])
                tpl_bytes = (project_dir / tpl_rel).read_bytes()
            msg_patches.append((lang, fname, pdata, tpl_bytes, tpl_rel))

    return {
        "assets": assets,
        "gamedata_patches": gamedata_patches,
        "terrain_patches": terrain_patches,
        "msg_patches": msg_patches,
    }


def _apply_msg_patch_entry(
    target_doc: msbt.MsbtDocument,
    label: str,
    text_val: str,
    *,
    encode_args: bool,
    arg_segments_map: dict[str, Any],
    patch_label: str = "",
) -> None:
    if label in arg_segments_map:
        segs = arg_segments_map[label]
        if (
            not isinstance(segs, list)
            or any(isinstance(s, bool) or not isinstance(s, (str, int)) for s in segs)
        ):
            raise ValueError(
                f"文本补丁 {patch_label} 中的条目 {label!r} arg_segments 格式无效"
            )
        rendered = (
            "".join(f"{{{s}}}" if isinstance(s, int) else s for s in segs)
            .strip()
            .replace("\ue201", "～")
        )
        if rendered != text_val:
            raise ValueError(
                f"文本补丁 {patch_label} 中的条目 {label!r} 文本与 arg_segments 不一致，"
                f"请同步修改文本与 arg_segments"
            )
        target_doc.set_segments(label, segs)
        return
    target_doc.set_text(label, text_val, encode_args=encode_args)


def apply_msg_patch_to_doc(
    target_doc: msbt.MsbtDocument,
    pdata: dict[str, Any],
    *,
    patch_label: str = "",
) -> None:
    """Apply an MSBT delta patch dict (`added`/`modified`/`removed` + arg metadata) to `target_doc` in-place."""
    global_encode_args = bool(pdata.get("encode_args", False))
    arg_labels_raw = pdata.get("arg_labels")
    has_arg_labels = isinstance(arg_labels_raw, list)
    arg_labels_set = {str(x) for x in arg_labels_raw} if has_arg_labels else set()
    arg_segments_raw = pdata.get("arg_segments")
    arg_segments_map = arg_segments_raw if isinstance(arg_segments_raw, dict) else {}

    def _entry_encode_args(label: str) -> bool:
        if has_arg_labels:
            return label in arg_labels_set
        return global_encode_args

    for k in pdata.get("removed", []):
        target_doc.remove_label(k)
    for k, v in pdata.get("modified", {}).items():
        _apply_msg_patch_entry(
            target_doc,
            k,
            v,
            encode_args=_entry_encode_args(k),
            arg_segments_map=arg_segments_map,
            patch_label=patch_label,
        )
    for k, v in pdata.get("added", {}).items():
        _apply_msg_patch_entry(
            target_doc,
            k,
            v,
            encode_args=_entry_encode_args(k),
            arg_segments_map=arg_segments_map,
            patch_label=patch_label,
        )


def apply_msg_template_patch_to_doc(
    target_doc: msbt.MsbtDocument,
    pdata: dict[str, Any],
    *,
    patch_label: str = "",
) -> None:
    """Apply a template-based MSBT patch (`template` + `texts` + arg metadata) to `target_doc` in-place."""
    global_encode_args = bool(pdata.get("encode_args", False))
    arg_labels_raw = pdata.get("arg_labels")
    has_arg_labels = isinstance(arg_labels_raw, list)
    arg_labels_set = {str(x) for x in arg_labels_raw} if has_arg_labels else set()
    arg_segments_raw = pdata.get("arg_segments")
    arg_segments_map = arg_segments_raw if isinstance(arg_segments_raw, dict) else {}

    def _entry_encode_args(label: str) -> bool:
        if has_arg_labels:
            return label in arg_labels_set
        return global_encode_args

    texts = pdata.get("texts", {})
    if has_arg_labels or arg_segments_map:
        for k, v in texts.items():
            segs = arg_segments_map.get(k)
            want_enc = _entry_encode_args(k)
            if k not in target_doc.labels:
                _apply_msg_patch_entry(
                    target_doc,
                    k,
                    v,
                    encode_args=want_enc,
                    arg_segments_map=arg_segments_map,
                    patch_label=patch_label,
                )
            elif isinstance(segs, list):
                _apply_msg_patch_entry(
                    target_doc,
                    k,
                    v,
                    encode_args=want_enc,
                    arg_segments_map=arg_segments_map,
                    patch_label=patch_label,
                )
            else:
                cur_v = target_doc._decode_entry(
                    target_doc.txt_entries[target_doc.labels[k]], preserve_args=want_enc,
                )
                if cur_v != v or target_doc.label_has_arg_tag(k) != want_enc:
                    target_doc.set_text(k, v, encode_args=want_enc)
        for k in list(target_doc.labels):
            if k not in texts:
                target_doc.remove_label(k)
    else:
        cur = target_doc.get_texts(preserve_args=global_encode_args)
        for k, v in texts.items():
            if cur.get(k) != v:
                target_doc.set_text(k, v, encode_args=global_encode_args)
        for k in list(cur):
            if k not in texts:
                target_doc.remove_label(k)


def load_msg_patch_doc(
    pdata: dict[str, Any],
    *,
    lang: str,
    fname: str,
    vanilla_root: Path | None = None,
    project_dir: Path | None = None,
    tpl_bytes: bytes | None = None,
    tpl_rel: str | None = None,
    base_van_doc: msbt.MsbtDocument | None = None,
) -> msbt.MsbtDocument:
    """Materialize an MSBT document from either a `template` patch or a delta patch."""
    patch_label = f"{lang}/{fname}.json"
    if tpl_bytes is None and isinstance(pdata.get("template"), str) and project_dir is not None:
        tpl_rel = str(pdata["template"])
        tpl_bytes = (project_dir / tpl_rel).read_bytes()

    if tpl_bytes is not None:
        doc = msbt.load_doc_bytes(tpl_bytes, compressed=bool(tpl_rel and tpl_rel.endswith(".zst")))
        apply_msg_template_patch_to_doc(doc, pdata, patch_label=patch_label)
        return doc

    if base_van_doc is not None:
        doc = copy.deepcopy(base_van_doc)
    else:
        if vanilla_root is None:
            raise FileNotFoundError(f"Missing vanilla root for MSBT patch {patch_label}")
        van_dir = _find_vanilla_msg_dir(vanilla_root, lang)
        if not van_dir or not (van_dir / fname).is_file():
            raise FileNotFoundError(f"Missing vanilla MSBT for {lang}/{fname}")
        doc = msbt.load_doc(str(van_dir / fname))
    apply_msg_patch_to_doc(doc, pdata, patch_label=patch_label)
    return doc


def resolve_project_gamedata_bin(
    project_dir: Path,
    van_gd: Path,
    fname: str,
) -> gb.BinFile | None:
    """Resolve effective `GameData/<fname>` for a built project: patch > assets/romfs > vanilla."""
    patch_p = project_dir / "patches" / "gamedata" / f"{fname}.patch.json"
    if patch_p.is_file():
        van_p = van_gd / fname
        if van_p.is_file():
            return apply_bin_patch(
                gb.read_bin(van_p),
                json.loads(patch_p.read_text(encoding="utf-8")),
            )
    asset_p = project_dir / "assets" / "romfs" / "GameData" / fname
    if asset_p.is_file():
        return gb.read_bin(asset_p)
    van_p = van_gd / fname
    if van_p.is_file():
        return gb.read_bin(van_p)
    return None


def _canonical_fs_path(path: Path) -> Path:
    """Resolve symlinks and `..` in OS traversal order, normalizing case on case-insensitive OSes."""
    resolved = str(Path(path).resolve(strict=False))
    if sys.platform in ("darwin", "win32"):
        resolved = resolved.lower()
    return Path(resolved)


_VANILLA_RESOURCE_DIR_NAMES = frozenset({
    "gamedata",
    "msg",
    "layout",
    "ui",
    "character",
    "movie",
    "sound",
    "romfs",
    "cnzh",
    "jpja",
    "usen",
    "euen",
    "eude",
    "eues",
    "eufr",
    "euit",
    "krko",
    "twzh",
    "uses",
    "usfr",
})


def _paths_overlap(a: Path, b: Path) -> bool:
    """Return True if `a` equals `b`, or either directory is an ancestor of the other."""
    if a == b:
        return True
    try:
        a.relative_to(b)
        return True
    except ValueError:
        pass
    try:
        b.relative_to(a)
        return True
    except ValueError:
        return False


def _collect_protected_vanilla_dirs(vanilla_root: Path, van_gd: Path) -> list[Path]:
    """Collect protected vanilla data/resource directories without banning unrelated repo subdirs."""
    protected: list[Path] = [van_gd]
    roots_to_scan: list[Path] = [van_gd.parent]
    if vanilla_root != van_gd.parent:
        roots_to_scan.append(vanilla_root)
    for base in roots_to_scan:
        if not base.is_dir():
            continue
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name.lower() in _VANILLA_RESOURCE_DIR_NAMES and (child.is_dir() or child.is_symlink()):
                protected.append(child)
    return protected


def _validate_clean_false_targets(
    out_romfs_dir: Path,
    canon_out: Path,
    expected_files: dict[Path, Any],
) -> None:
    """Ensure every non-clean write target stays strictly inside `out_romfs_dir` with zero symlink traversal."""
    if out_romfs_dir.is_symlink():
        raise ValueError(f"输出根目录为符号链接，已中止非清理构建: {out_romfs_dir}")
    for rel_p in sorted(expected_files.keys(), key=str):
        cur = out_romfs_dir
        for part in rel_p.parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"输出目录内存在符号链接，已中止非清理构建: {cur}")
        if cur.exists() and cur.is_dir():
            raise ValueError(f"输出目标路径为目录而非文件，已中止非清理构建: {cur}")
        canon_dest = _canonical_fs_path(cur)
        try:
            canon_dest.relative_to(canon_out)
        except ValueError as exc:
            raise ValueError(f"输出目标路径逃逸出输出目录，已中止非清理构建: {cur}") from exc
        if canon_dest == canon_out:
            raise ValueError(f"输出目标路径不能与输出根目录相同: {cur}")


def build_mod(
    vanilla_root: Path,
    project_dir: Path,
    out_romfs_dir: Path,
    *,
    clean: bool = True,
    lock_timeout_sec: float | None = None,
) -> dict[str, int]:
    """Compile a Mod project directory back into a playable romfs/ directory."""
    van_gd = _find_vanilla_gamedata(vanilla_root)
    out_romfs_dir = Path(out_romfs_dir)

    if out_romfs_dir.is_symlink() or (out_romfs_dir.exists() and not out_romfs_dir.is_dir()):
        raise ValueError(f"输出目录路径无效（符号链接或非目录）: {out_romfs_dir}")

    canon_out = _canonical_fs_path(out_romfs_dir)
    canon_proj = _canonical_fs_path(Path(project_dir))
    canon_van = _canonical_fs_path(Path(vanilla_root))

    if _paths_overlap(canon_out, canon_proj):
        raise ValueError(f"输出目录不能与补丁工程目录重叠: {out_romfs_dir}")
    if canon_out == canon_van:
        raise ValueError(f"输出目录不能直接指向原版根目录: {out_romfs_dir}")
    for pdir in _collect_protected_vanilla_dirs(Path(vanilla_root), van_gd):
        canon_pdir = _canonical_fs_path(pdir)
        if _paths_overlap(canon_out, canon_pdir):
            raise ValueError(f"输出目录不能与原版资源目录重叠 ({pdir}): {out_romfs_dir}")

    # Rebind to OS-resolved path so subsequent staging/write/rename ops match validated semantics.
    out_romfs_dir = out_romfs_dir.resolve(strict=False)

    with project_export_lock(project_dir, timeout_sec=lock_timeout_sec):
        snapshot = _read_project_snapshot(project_dir)

    out_parent = out_romfs_dir.parent
    out_parent.mkdir(parents=True, exist_ok=True)
    tmp_stage = Path(tempfile.mkdtemp(dir=out_parent, prefix=f".{out_romfs_dir.name}.build-"))

    counts = {"assets": 0, "gamedata": 0, "terrains": 0, "msg": 0}
    expected_files: dict[Path, tuple[str, bytes | None, Any]] = {}

    try:
        # 1. Write assets first
        for rel, blob in snapshot["assets"]:
            rel_p = Path(rel)
            dest = tmp_stage / rel_p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            expected_files[rel_p] = ("asset", blob, None)
            counts["assets"] += 1

        # 2. Apply GameData/*.bin patches
        for gd_rel, patch in snapshot["gamedata_patches"]:
            van_bin = van_gd / gd_rel
            if not van_bin.is_file():
                raise FileNotFoundError(f"Missing vanilla GameData bin: {van_bin}")
            patched_bf = apply_bin_patch(gb.read_bin(van_bin), patch)
            bin_bytes = gb.write_bin(patched_bf)
            rel_p = Path("GameData") / gd_rel
            dest = tmp_stage / rel_p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(bin_bytes)
            expected_files[rel_p] = ("gamedata", bin_bytes, len(patched_bf.tables))
            counts["gamedata"] += 1

        # 3. Apply Terrains/*.txt patches
        for t_rel, obj in snapshot["terrain_patches"]:
            t_bytes = json.dumps(obj, ensure_ascii=False, indent=4).encode("utf-8")
            rel_p = Path("GameData") / "Terrains" / t_rel
            dest = tmp_stage / rel_p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(t_bytes)
            expected_files[rel_p] = ("terrain", t_bytes, None)
            counts["terrains"] += 1

        # 4. Apply Msg/<lang>/*.msbt.zst patches
        for lang, fname, pdata, tpl_bytes, tpl_rel in snapshot["msg_patches"]:
            doc = load_msg_patch_doc(
                pdata,
                lang=lang,
                fname=fname,
                vanilla_root=vanilla_root,
                tpl_bytes=tpl_bytes,
                tpl_rel=tpl_rel,
            )
            rel_p = Path("Msg") / lang / fname
            dest = tmp_stage / rel_p
            dest.parent.mkdir(parents=True, exist_ok=True)
            is_zst = dest.name.endswith(".zst")
            raw_msbt = doc.to_bytes()
            if is_zst:
                import zstandard
                expected_msbt_bytes = zstandard.ZstdCompressor(level=19).compress(raw_msbt)
            else:
                expected_msbt_bytes = raw_msbt
            dest.write_bytes(expected_msbt_bytes)
            expected_files[rel_p] = (
                "msg",
                expected_msbt_bytes,
                (raw_msbt, dict(doc.labels), list(doc.txt_entries), is_zst),
            )
            counts["msg"] += 1

        # 5. Full disk readback verification inside temp dir BEFORE touching out_romfs_dir
        actual_files: set[Path] = set()
        for root_str, dirnames, filenames in os.walk(tmp_stage, followlinks=False):
            root_p = Path(root_str)
            for dn in dirnames:
                dp = root_p / dn
                if dp.is_symlink():
                    raise RuntimeError(f"构建回读校验失败（检测到非法符号链接目录）: {dp.relative_to(tmp_stage)}")
            for fn in filenames:
                fp = root_p / fn
                if fp.is_symlink():
                    raise RuntimeError(f"构建回读校验失败（检测到非法符号链接文件）: {fp.relative_to(tmp_stage)}")
                actual_files.add(fp.relative_to(tmp_stage))

        expected_keys = set(expected_files.keys())
        if actual_files != expected_keys:
            missing = sorted(str(p) for p in expected_keys - actual_files)
            extra = sorted(str(p) for p in actual_files - expected_keys)
            raise RuntimeError(
                f"构建回读校验失败（暂存文件清单不一致）：缺失={missing[:5]}，多余={extra[:5]}"
            )

        for rel_p, (kind, exp_bytes, meta) in sorted(expected_files.items(), key=lambda kv: str(kv[0])):
            staged_p = tmp_stage / rel_p
            disk_bytes = staged_p.read_bytes()
            if exp_bytes is not None and disk_bytes != exp_bytes:
                raise RuntimeError(f"构建回读校验失败（字节不一致）: {rel_p}")
            if kind == "gamedata":
                rb_bf = gb.read_bin(disk_bytes)
                if len(rb_bf.tables) != meta:
                    raise RuntimeError(
                        f"构建回读校验失败（表数量不一致）: {rel_p} 预期={meta}，实际={len(rb_bf.tables)}"
                    )
            elif kind == "terrain":
                json.loads(disk_bytes.decode("utf-8"))
            elif kind == "msg":
                exp_raw_msbt, exp_labels, exp_txts, is_zst = meta
                if is_zst:
                    import zstandard
                    dctx = zstandard.ZstdDecompressor().decompressobj()
                    try:
                        decompressed = dctx.decompress(disk_bytes)
                    except Exception as exc:
                        raise RuntimeError(f"构建回读校验失败（MSBT Zstd 解压失败）: {rel_p}: {exc}") from exc
                    if not dctx.eof or dctx.unused_data:
                        raise RuntimeError(
                            f"构建回读校验失败（MSBT Zstd 帧不完整或存在尾部垃圾字节）: {rel_p}"
                        )
                else:
                    decompressed = disk_bytes
                if decompressed != exp_raw_msbt:
                    raise RuntimeError(f"构建回读校验失败（MSBT 解压字节不一致）: {rel_p}")
                rb_doc = msbt.MsbtDocument(decompressed)
                if rb_doc.labels != exp_labels or rb_doc.txt_entries != exp_txts:
                    raise RuntimeError(f"构建回读校验失败（MSBT 内容不一致）: {rel_p}")

        # 6. Atomic delivery
        if clean:
            if not out_romfs_dir.exists():
                os.rename(tmp_stage, out_romfs_dir)
            else:
                backup_dir = out_parent / f".{out_romfs_dir.name}.bak-{os.getpid()}-{time.monotonic_ns()}"
                os.rename(out_romfs_dir, backup_dir)
                try:
                    os.rename(tmp_stage, out_romfs_dir)
                except BaseException as swap_exc:
                    try:
                        os.rename(backup_dir, out_romfs_dir)
                    except Exception as rb_exc:
                        raise RuntimeError(
                            f"替换输出目录失败且自动回滚失败，旧目录保留在 {backup_dir}: {rb_exc}"
                        ) from swap_exc
                    raise
                shutil.rmtree(backup_dir, ignore_errors=True)
        else:
            _validate_clean_false_targets(out_romfs_dir, canon_out, expected_files)
            writes = [
                (out_romfs_dir / rel_p, (tmp_stage / rel_p).read_bytes())
                for rel_p in sorted(expected_files.keys(), key=str)
            ]
            out_romfs_dir.mkdir(parents=True, exist_ok=True)
            if writes:
                atomic_commit_files(writes)

        return counts
    finally:
        if tmp_stage.exists():
            shutil.rmtree(tmp_stage, ignore_errors=True)


def load_and_validate_manifest(manifest_path: Path) -> dict[str, Any]:
    """Read and validate an existing mod.json manifest before mutating a patch project."""
    if not manifest_path.exists():
        return {}
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"已有补丁工程清单 mod.json 无法解析: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError("已有补丁工程清单 mod.json 格式无效：顶层必须为 JSON 对象")
    for list_field in ("gamedata_patches", "msg_patches", "terrain_patches"):
        if list_field in loaded:
            val = loaded[list_field]
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ValueError(f"已有补丁工程清单 mod.json 字段 {list_field!r} 必须为字符串列表")
    if "asset_files_count" in loaded:
        cnt = loaded["asset_files_count"]
        if isinstance(cnt, bool) or not isinstance(cnt, int):
            raise ValueError("已有补丁工程清单 mod.json 字段 'asset_files_count' 必须为整数")
    for map_field in ("item_editor_exports", "item_editor_tombstones", "map_editor_exports"):
        if map_field in loaded:
            exp = loaded[map_field]
            if not isinstance(exp, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in exp.items()):
                raise ValueError(f"已有补丁工程清单 mod.json 字段 {map_field!r} 必须为字符串映射")
    return loaded


_PROJECT_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: dict[str, threading.RLock] = {}
_PROJECT_LOCK_DEPTH: dict[str, int] = {}


def _canonical_project_lock_key(project_dir: Path) -> str:
    """Compute a filesystem-identity lock key invariant across subdir creation and case aliases."""
    cur = Path(os.path.abspath(str(project_dir)))
    tail: list[str] = []
    case_insensitive = sys.platform in ("darwin", "win32")
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name.lower() if case_insensitive else cur.name)
        cur = parent
    base_rp = os.path.realpath(cur if cur.exists() else project_dir)
    if case_insensitive:
        base_rp = base_rp.lower()
    full_path = os.path.normpath(os.path.join(base_rp, *reversed(tail))) if tail else os.path.normpath(base_rp)
    return f"path:{full_path}"


_PROJECT_LOCK_TIMEOUT_SEC = 15.0
_LOCK_RETRY_ERRNOS = frozenset(
    err
    for name in ("EACCES", "EAGAIN", "EWOULDBLOCK", "EDEADLK", "EDEADLOCK")
    if (err := getattr(errno, name, None)) is not None
)


def _is_transient_lock_error(exc: OSError) -> bool:
    if exc.errno in _LOCK_RETRY_ERRNOS:
        return True
    winerr = getattr(exc, "winerror", None)
    return winerr in (32, 33, 36)


def _retry_nonblocking_lock(lock_op: Any, *, deadline: float, wait_limit: float) -> None:
    attempts = 0
    last_exc: OSError | None = None
    while True:
        if attempts > 0 and time.monotonic() >= deadline:
            raise TimeoutError(f"等待工程文件锁超时 ({wait_limit:.3f}s): {last_exc}") from last_exc
        attempts += 1
        try:
            lock_op()
            return
        except OSError as exc:
            if not _is_transient_lock_error(exc):
                raise
            last_exc = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"等待工程文件锁超时 ({wait_limit:.3f}s): {exc}") from exc
            time.sleep(min(0.02, remaining))


def _acquire_file_lock(fh: Any, *, deadline: float, wait_limit: float) -> None:
    try:
        import fcntl
        _retry_nonblocking_lock(
            lambda: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB),
            deadline=deadline,
            wait_limit=wait_limit,
        )
        return
    except ImportError:
        pass
    if sys.platform == "win32":
        import msvcrt
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        lock_mode = getattr(msvcrt, "LK_NBLCK", msvcrt.LK_LOCK)

        def _win_try_lock() -> None:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), lock_mode, 1)

        _retry_nonblocking_lock(_win_try_lock, deadline=deadline, wait_limit=wait_limit)


def _release_file_lock(fh: Any) -> None:
    try:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return
    except ImportError:
        pass
    if sys.platform == "win32":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def project_export_lock(project_dir: Path, *, timeout_sec: float | None = None) -> Iterator[None]:
    """Serialize read-modify-write exports on the same patch project across threads and processes."""
    wait_limit = _PROJECT_LOCK_TIMEOUT_SEC if timeout_sec is None else max(0.0, float(timeout_sec))
    deadline = time.monotonic() + wait_limit
    key = _canonical_project_lock_key(project_dir)
    with _PROJECT_LOCKS_GUARD:
        tlock = _PROJECT_LOCKS.get(key)
        if tlock is None:
            tlock = threading.RLock()
            _PROJECT_LOCKS[key] = tlock

    remaining = deadline - time.monotonic()
    t_acquired = tlock.acquire(timeout=remaining) if remaining > 0 else tlock.acquire(blocking=False)
    if not t_acquired:
        raise TimeoutError(f"等待工程线程锁超时 ({wait_limit:.3f}s): {project_dir}")

    try:
        depth = _PROJECT_LOCK_DEPTH.get(key, 0)
        if depth > 0:
            _PROJECT_LOCK_DEPTH[key] = depth + 1
            try:
                yield
            finally:
                _PROJECT_LOCK_DEPTH[key] = depth
            return

        lock_name = f"fefw-proj-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}.lock"
        lock_path = Path(tempfile.gettempdir()) / lock_name
        fh = open(lock_path, "a+b")
        acquired = False
        try:
            _acquire_file_lock(fh, deadline=deadline, wait_limit=wait_limit)
            acquired = True
            _PROJECT_LOCK_DEPTH[key] = 1
            yield
        finally:
            _PROJECT_LOCK_DEPTH.pop(key, None)
            try:
                if acquired:
                    _release_file_lock(fh)
            finally:
                fh.close()
    finally:
        tlock.release()


def _write_exclusive_temp_file(dest: Path, blob: bytes, *, tag: str) -> Path:
    """Create a unique temp file beside `dest` exclusively via mkstemp and write `blob` via fd."""
    fd, raw_path = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.{tag}-")
    tmp_path = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def atomic_commit_files(
    writes: list[tuple[Path, bytes]],
    unlinks: list[Path] = (),
    expected_originals: dict[Path, bytes | None] | None = None,
) -> None:
    """Atomically apply file writes and unlinks with snapshot verification and symlink-safe rollback."""
    tmp_paths: list[tuple[Path, Path]] = []
    originals: list[tuple[Path, tuple[str, Any] | None]] = []
    recorded: set[Path] = set()
    applied: list[Path] = []

    def _capture_entry(path: Path) -> tuple[str, Any] | None:
        if path.is_symlink():
            return ("symlink", os.readlink(path))
        if path.is_file():
            return ("file", path.read_bytes())
        return None

    def _record_original(path: Path) -> None:
        if path in recorded:
            return
        recorded.add(path)
        originals.append((path, _capture_entry(path)))

    try:
        if expected_originals:
            for exp_path, exp_bytes in expected_originals.items():
                if exp_path.is_symlink():
                    raise ValueError(f"并发冲突或目标异常（符号链接）: {exp_path}")
                cur_bytes = exp_path.read_bytes() if exp_path.is_file() else None
                if cur_bytes != exp_bytes:
                    raise ValueError(f"并发冲突：{exp_path.name} 在读取后已被其他导出更新，请重试导出以合并最新清单")

        for dest, blob in writes:
            dest.parent.mkdir(parents=True, exist_ok=True)
            _record_original(dest)
            tmp_path = _write_exclusive_temp_file(dest, blob, tag="tmp")
            tmp_paths.append((dest, tmp_path))

        for dest in unlinks:
            _record_original(dest)

        for dest, tmp_path in tmp_paths:
            os.replace(tmp_path, dest)
            applied.append(dest)

        for dest in unlinks:
            dest.unlink(missing_ok=True)
            applied.append(dest)
    except Exception:
        for _dest, tmp_path in tmp_paths:
            tmp_path.unlink(missing_ok=True)
        orig_map = dict(originals)
        for dest in reversed(applied):
            orig = orig_map.get(dest)
            if orig is None:
                dest.unlink(missing_ok=True)
            elif orig[0] == "symlink":
                dest.unlink(missing_ok=True)
                os.symlink(orig[1], dest)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                rb_tmp = _write_exclusive_temp_file(dest, orig[1], tag="rb")
                try:
                    os.replace(rb_tmp, dest)
                finally:
                    rb_tmp.unlink(missing_ok=True)
        raise
