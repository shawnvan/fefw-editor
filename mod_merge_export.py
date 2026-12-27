"""mod_merge_export.py - Layer 3 merge build, readback verification, staging, and atomic export.

Depends only on stdlib, leaf/core modules, Layer 0 (`mod_merge_models`, `mod_merge_diagnostics`),
Layer 1 (`mod_merge_inputs`), and Layer 2 (`mod_merge_validate`). No dependency on `mod_merge_analyze`.
Uses module-attribute calls (`os.walk`, `os.rename`, `shutil.rmtree`, `tempfile.mkdtemp`, `gb.read_bin`,
`mm_inputs.*`, `mm_validate.*`) for monkeypatch safety.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any, Callable
import unicodedata

import gamedata_bin as gb
import gamedata_verify as gv
import merge_adapters as ma
import mod_global_save as mgs
import mod_merge_bin_structure as mmbs
import mod_merge_diagnostics as mmpf
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_inputs as mm_inputs
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_merge_validate as mm_validate
import mod_project as mp
import mod_session_base as msb
from mod_merge_models import (
    CHOICE_A,
    CHOICE_B,
    CHOICE_BASE,
    FaceBaselineRecord,
    FileDigest,
    FilePlan,
    MergeBlockedError,
    MergeCancelledError,
    MergeConflictUnresolvedError,
    MergePathError,
    MergePlan,
    MergeStaleInputError,
    MergeValidationError,
    RESOURCE_TABLE_NAME,
    _bins_structurally_equal,
    _find_rel_by_lower,
    _is_valid_choice,
    build_effective_items_for_choices,
    make_conflict_id,
    make_resource_conflict_id,
)

def _write_staged_blob(dest: Path, blob: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)


def _collect_protected_inodes_merge(
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
    *,
    vanilla_raw: Path | None = None,
    face_baseline_records: dict[str, FaceBaselineRecord] | None = None,
    icon_baseline_records: dict[str, FaceBaselineRecord] | None = None,
) -> set[tuple[int, int]]:
    roots = list(
        msb.protected_roots(
            van_base,
            van_gd,
            romfs_root,
            protect_romfs=True,
            include_romfs_root=True,
        )
    )
    for base_dir in mm_inputs._vanilla_face_candidate_roots(van_base, van_gd, vanilla_raw):
        for sub in ("CNzh", "JPja", "Msg", "Layout", "UI"):
            cand = base_dir / sub
            if cand.is_dir():
                roots.append(cand)
    for rec_map in (face_baseline_records, icon_baseline_records):
        if rec_map:
            for rec in rec_map.values():
                if rec.exists and rec.resolved_path is not None:
                    fdir = rec.resolved_path.parent
                    if fdir.is_dir():
                        roots.append(fdir)
    return msb.collect_file_inodes(roots)


def validate_merge_export_target(
    plan: MergePlan,
    selected_dir: Path,
    *,
    romfs_root: Path | None = None,
) -> tuple[Path, Path, bool]:
    """Validate export target directory against G0, vanilla, read-only RomFS, Mod A, Mod B, and emptiness."""
    eff_romfs = Path(romfs_root) if romfs_root is not None else plan.romfs_root
    raw_dir, out_romfs, deliver_into_selected = mgs.resolve_export_romfs_target(Path(selected_dir))

    # Reject G0 structure in target
    t_state, _t_pack, t_reason = msb.classify_g0_dir(raw_dir, out_romfs)
    if t_state != "none":
        raise MergePathError(
            f"导出目录包含 G0 Mod 结构，禁止按普通 RomFS 写入：{raw_dir}"
            + (f"（{t_reason}）" if t_reason else "")
        )

    # Reject overlap with vanilla or configured read-only RomFS asset root (symlink-aware)
    for cand in (raw_dir, out_romfs):
        try:
            msb.ensure_not_protected_dir(
                cand,
                "Mod 合并导出",
                plan.vanilla_root,
                plan.vanilla_gamedata,
                eff_romfs,
                protect_romfs=True,
                forbid_ancestor=True,
            )
        except ValueError as exc:
            raise MergePathError(str(exc)) from exc
        for base_dir in mm_inputs._vanilla_face_candidate_roots(
            plan.vanilla_root, plan.vanilla_gamedata, plan.vanilla_raw
        ):
            for sub in ("CNzh", "JPja", "Msg", "Layout", "UI"):
                bdir = base_dir / sub
                if bdir.is_dir() and mm_inputs._paths_overlap(cand, bdir):
                    raise MergePathError(f"导出目录不能与原版基线子目录重叠：{cand} <-> {bdir}")
        for domain_lbl, rec_map in (
            ("头像", plan.face_baseline_records),
            ("图标", plan.icon_baseline_records),
        ):
            for rec in rec_map.values():
                if rec.exists and rec.resolved_path is not None:
                    res_dir = rec.resolved_path.parent
                    if mm_inputs._paths_overlap(cand, res_dir):
                        raise MergePathError(
                            f"导出目录不能与已解析的原版{domain_lbl}资源目录重叠：{cand} <-> {res_dir}"
                        )
                    if res_dir.name.lower() == "textures" and res_dir.parent.name.lower() == "layout":
                        if mm_inputs._paths_overlap(cand, res_dir.parent):
                            raise MergePathError(
                                f"导出目录不能与已解析的原版{domain_lbl}资源目录重叠：{cand} <-> {res_dir.parent}"
                            )

    # Reject overlap with Mod A and Mod B (including raw path, resolved root, and parent of romfs/)
    forbidden_sources: list[tuple[str, Path]] = []
    for lbl, raw_p, res_p in (
        ("Mod A", plan.mod_a_raw, plan.mod_a_root),
        ("Mod B", plan.mod_b_raw, plan.mod_b_root),
    ):
        for sp in (raw_p, res_p):
            forbidden_sources.append((lbl, sp))
        if res_p.name.lower() == "romfs":
            forbidden_sources.append((lbl, res_p.parent))

    for lbl, src_root in forbidden_sources:
        if mm_inputs._paths_overlap(raw_dir, src_root) or mm_inputs._paths_overlap(out_romfs, src_root):
            raise MergePathError(f"导出目录不能与源 {lbl} 目录重叠：{raw_dir} <-> {src_root}")

    # Target must be an empty directory (or not yet created)
    if raw_dir.exists() or raw_dir.is_symlink():
        if not raw_dir.is_dir():
            raise MergePathError(f"导出目标路径不是目录：{raw_dir}")
        non_meta = [p for p in raw_dir.iterdir() if not mp.is_macos_metadata(p.name)]
        if non_meta:
            raise MergePathError(
                f"导出目标目录必须为空目录（当前已有 {len(non_meta)} 项内容）：{raw_dir}"
            )

    return raw_dir, out_romfs, deliver_into_selected




# ---------------------------------------------------------------------------
# Unified Confirmed Cross-File Reference & Companion Dependency Registry
# ---------------------------------------------------------------------------





def _lookup_value_by_row_id(
    bf: gb.BinFile,
    table_name: str,
    group_name: str,
    row_id: str,
    field_name: str,
) -> tuple[bool, Any]:
    """Read back a field value using our stable canonical `row_id`."""
    tbl = bf.table(table_name)
    if tbl is None:
        return False, None

    if row_id.startswith("matrix:"):
        pair = row_id[len("matrix:"):]
        if "::" not in pair:
            return False, None
        rk, ck = pair.split("::", 1)
        keys = [r.key for r in tbl.rows]
        if rk not in keys or ck not in keys:
            return False, None
        r = next(r for r in tbl.rows if r.key == rk)
        vec = r.values.get(field_name)
        c_idx = keys.index(ck)
        if not isinstance(vec, list) or c_idx >= len(vec):
            return False, None
        return True, int(vec[c_idx])

    if tbl.kind == 2:
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            return False, None
        rows = grp.rows
    else:
        rows = tbl.rows

    if row_id.startswith("stage:"):
        try:
            idx = int(row_id[len("stage:"):])
        except ValueError:
            return False, None
        if idx < 0 or idx >= len(rows):
            return False, None
        return (field_name in rows[idx].values), rows[idx].values.get(field_name)

    if row_id.startswith("key:"):
        key = row_id[len("key:"):]
        row = next((r for r in rows if r.key == key), None)
        if row is None:
            return False, None
        return (field_name in row.values), row.values.get(field_name)

    if row_id.startswith("cat:"):
        cat = row_id[len("cat:"):]
        row = next((r for r in rows if str(r.values.get("カテゴリ")) == cat), None)
        if row is None:
            return False, None
        return (field_name in row.values), row.values.get(field_name)

    if row_id.startswith("shop_er:"):
        er_str = row_id[len("shop_er:"):]
        row = next((r for r in rows if str(r.excel_row) == er_str), None)
        if row is None:
            return False, None
        return (field_name in row.values), row.values.get(field_name)

    return False, None


def _deliver_into_empty_dir(target_dir: Path, stage_dir: Path) -> None:
    """Deliver staged entries into an empty directory WITHOUT ever removing or overwriting pre-existing files."""
    if not target_dir.is_dir() or target_dir.is_symlink():
        raise MergePathError(f"交付目标目录无效或已被替换：{target_dir}")
    pre_existing = [p for p in target_dir.iterdir() if not mp.is_macos_metadata(p.name)]
    if pre_existing:
        raise MergePathError(
            f"交付前检测到目标目录已非空（新增了 {len(pre_existing)} 项内容，例如 {pre_existing[0].name}），"
            f"已中止交付并保留原有文件：{target_dir}"
        )

    moved_by_us: list[Path] = []
    moved_names: set[str] = set()
    try:
        for item in sorted(stage_dir.iterdir(), key=lambda p: p.name):
            # Abort if any external file appeared in target_dir between moves
            unexpected = [
                p for p in target_dir.iterdir()
                if not mp.is_macos_metadata(p.name) and p.name not in moved_names
            ]
            if unexpected:
                raise MergePathError(
                    f"交付期间检测到目标目录出现新文件（{unexpected[0].name}），已中止交付并回滚本次写入：{target_dir}"
                )
            dest = target_dir / item.name
            if dest.exists() or dest.is_symlink():
                raise MergePathError(
                    f"交付目标路径已存在外部文件或目录（{dest.name}），已中止交付并保留原有内容：{dest}"
                )
            if item.is_dir() and not item.is_symlink():
                try:
                    os.rename(item, dest)
                except OSError as exc:
                    raise MergePathError(f"交付目录 {item.name} 失败（目标可能非空）：{exc}") from exc
            else:
                # Non-overwriting file move: hardlink fails atomically with FileExistsError if dest appeared
                try:
                    os.link(item, dest)
                    item.unlink()
                except FileExistsError as exc:
                    raise MergePathError(
                        f"交付目标路径已存在外部文件（{dest.name}），已中止交付并保留原有内容：{dest}"
                    ) from exc
                except OSError:
                    fd = os.open(str(dest), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    try:
                        os.write(fd, item.read_bytes())
                    finally:
                        os.close(fd)
                    item.unlink()
            moved_by_us.append(dest)
            moved_names.add(item.name)
    except BaseException:
        # Roll back ONLY entries moved by this export; never touch pre-existing/user files
        for p in reversed(moved_by_us):
            try:
                if p.is_symlink() or p.is_file():
                    p.unlink(missing_ok=True)
                elif p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
        raise


def _build_merged_bin_for_export(
    rel_posix: str,
    van_bf: gb.BinFile,
    a_bf: gb.BinFile,
    b_bf: gb.BinFile,
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None],
    a_file_present: bool,
    b_file_present: bool,
    dispos_absent_out: dict[str, set[int]] | None = None,
) -> tuple[bytes, gb.BinFile, mmbs.BinBuildManifest, str | None]:
    """Recompute a single merged BIN from original 3-way inputs and return `(blob, bf, manifest, write_err)`."""
    if mmd.is_dispos_rel_path(rel_posix):
        blob_opt, m_info = mmd.merge_dispos_three_way(
            van_bf,
            a_bf,
            b_bf,
            rel_path=rel_posix,
            a_file_present=a_file_present,
            b_file_present=b_file_present,
            conflict_resolver=conflict_resolver,
            return_bin_file=True,
        )
        if m_info.get("conflicts"):
            raise MergeConflictUnresolvedError(
                f"{rel_posix} 仍存在未解决冲突：{m_info['conflicts'][:3]}"
            )
        out_bf = m_info["bin_file"]
        write_err = m_info.get("write_error")
        if dispos_absent_out is not None:
            for gn, ers in (m_info.get("absent_dispos_rows") or {}).items():
                dispos_absent_out.setdefault(gn, set()).update(ers)
        omitted = (write_err is None) and _bins_structurally_equal(van_bf, out_bf)
        manifest = mmbs.BinBuildManifest(
            rel_path=rel_posix,
            omitted=omitted,
            expected_bf=copy.deepcopy(out_bf),
            structural_tables={mmd.DISPOS_TABLE_NAME},
        )
        if write_err is None and blob_opt is not None:
            gv.verify_raw_bin_bytes(blob_opt)
            bf = gb.read_bin(blob_opt)
            return blob_opt, bf, manifest, None
        return b"", out_bf, manifest, (write_err or "Dispos 二进制序列化失败")

    blob, m_info = ma.merge_bin_three_way(
        van_bf,
        a_bf,
        b_bf,
        conflict_resolver=conflict_resolver,
        strict_identity=True,
        enable_structural_conflicts=True,
        rel_path=rel_posix,
        a_file_present=a_file_present,
        b_file_present=b_file_present,
        return_bin_file=True,
    )
    if m_info.get("conflicts"):
        raise MergeConflictUnresolvedError(
            f"{rel_posix} 仍存在未解决冲突：{m_info['conflicts'][:3]}"
        )
    out_bf: gb.BinFile = m_info["bin_file"]
    write_err: str | None = m_info.get("write_error")
    struct_s = m_info.get("structural") or {}
    omitted = (write_err is None) and _bins_structurally_equal(van_bf, out_bf)
    manifest = mmbs.BinBuildManifest(
        rel_path=rel_posix,
        omitted=omitted,
        expected_bf=copy.deepcopy(out_bf),
        absent_row_keys={k: set(v) for k, v in (struct_s.get("absent_row_keys") or {}).items()},
        absent_group_names={k: set(v) for k, v in (struct_s.get("absent_group_names") or {}).items()},
        structural_tables=set(struct_s.get("structural_tables") or ()),
    )
    if write_err is None:
        gv.verify_raw_bin_bytes(blob)
        bf = gb.read_bin(blob)
    else:
        bf = out_bf
    return blob, bf, manifest, write_err


def _normalize_output_path_segment_key(segment: str) -> str:
    """Build a Unicode-NFC + casefold + NFC comparison key for one path segment.

    Used ONLY for collision/structure detection; never mutates or renames output paths.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", segment).casefold())


def _detect_staged_output_path_collisions(
    rel_paths: Any,
) -> list[tuple[str, str, str]]:
    """Detect case/Unicode-equivalent exact path collisions and file/ancestor-directory collisions.

    Compares full path segments only (NFC + casefold + NFC), so sibling prefixes like `UI/Other` and
    `UI/Other2/note.txt` and non-equivalent names like `UI/caf\u00e9.txt` and `UI/cafe.txt` are
    legally allowed. Returns deterministic sorted unique `(kind, path_a, path_b)` tuples without
    mutating or deduplicating the original filenames.
    """
    seen_files_norm: dict[str, str] = {}
    seen_dirs_norm: dict[str, str] = {}
    collisions: set[tuple[str, str, str]] = set()
    for rel_posix in sorted(rel_paths):
        parts = tuple(p for p in rel_posix.split("/") if p)
        if not parts:
            continue
        norm_parts = tuple(_normalize_output_path_segment_key(p) for p in parts)
        full_norm = "/".join(norm_parts)
        prev_file = seen_files_norm.get(full_norm)
        if prev_file is not None and prev_file != rel_posix:
            p1, p2 = sorted((prev_file, rel_posix))
            kind = "case_collision" if p1.lower() == p2.lower() else "unicode_collision"
            collisions.add((kind, p1, p2))
        prev_dir_child = seen_dirs_norm.get(full_norm)
        if prev_dir_child is not None:
            p1, p2 = sorted((rel_posix, prev_dir_child))
            collisions.add(("file_dir_collision", p1, p2))
        for i in range(1, len(parts)):
            anc_norm = "/".join(norm_parts[:i])
            anc_file = seen_files_norm.get(anc_norm)
            if anc_file is not None:
                p1, p2 = sorted((anc_file, rel_posix))
                collisions.add(("file_dir_collision", p1, p2))
            seen_dirs_norm.setdefault(anc_norm, rel_posix)
        seen_files_norm.setdefault(full_norm, rel_posix)
    return sorted(collisions)


def _detect_illegal_top_level_romfs_paths(rel_paths: Any) -> list[str]:
    """Return sorted output paths whose top-level segment is `romfs` (case/Unicode-insensitive).

    Catches both a top-level regular file `romfs` (e.g. `ModA/romfs/romfs`) and nested `romfs/...`,
    while allowing legal paths like `UI/romfs.txt`, `UI/romfs/note.txt`, or `romfs.txt`.
    """
    illegal: list[str] = []
    for rel_posix in sorted(rel_paths):
        parts = tuple(p for p in rel_posix.split("/") if p)
        if parts and _normalize_output_path_segment_key(parts[0]) == "romfs":
            illegal.append(rel_posix)
    return illegal


def _verify_staged_physical_manifest(stage_romfs: Path, written_rels: list[str]) -> None:
    """Verify staged physical files match `written_rels` 1-to-1 with unique inodes before delivery."""
    def _on_walk_error(exc: OSError) -> None:
        err_target = exc.filename or str(stage_romfs)
        raise MergePathError(
            f"交付前暂存文件清单核验失败：遍历暂存目录失败（{err_target}）：{exc}"
        ) from exc

    disk_inodes: set[tuple[int, int]] = set()
    disk_file_count = 0
    for cur_root, dirnames, filenames in os.walk(
        stage_romfs, followlinks=False, onerror=_on_walk_error
    ):
        cur_path = Path(cur_root)
        for dname in dirnames:
            dp = cur_path / dname
            try:
                dst = dp.lstat()
            except OSError as exc:
                raise MergePathError(
                    f"交付前暂存文件清单核验失败：读取暂存目录状态失败（{dp.relative_to(stage_romfs).as_posix()!r}）：{exc}"
                ) from exc
            if stat.S_ISLNK(dst.st_mode):
                raise MergePathError(
                    f"交付前暂存文件清单核验失败：检测到符号链接目录 {dp.relative_to(stage_romfs).as_posix()!r}，已中止交付。"
                )
        for fname in filenames:
            fp = cur_path / fname
            try:
                st = fp.lstat()
            except OSError as exc:
                raise MergePathError(
                    f"交付前暂存文件清单核验失败：读取暂存文件状态失败（{fp.relative_to(stage_romfs).as_posix()!r}）：{exc}"
                ) from exc
            if stat.S_ISLNK(st.st_mode):
                raise MergePathError(
                    f"交付前暂存文件清单核验失败：检测到符号链接文件 {fp.relative_to(stage_romfs).as_posix()!r}，已中止交付。"
                )
            disk_inodes.add((st.st_dev, st.st_ino))
            disk_file_count += 1

    expected_inode_to_rel: dict[tuple[int, int], str] = {}
    for rel_posix in written_rels:
        staged_p = stage_romfs / rel_posix
        try:
            st = staged_p.lstat()
        except OSError as exc:
            raise MergePathError(
                f"交付前暂存文件清单核验失败：读取预期输出文件状态失败（{rel_posix!r}）：{exc}"
            ) from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise MergePathError(
                f"交付前暂存文件清单核验失败：预期输出文件不存在或不是普通文件：{rel_posix!r}，已中止交付。"
            )
        key = (st.st_dev, st.st_ino)
        prev_rel = expected_inode_to_rel.get(key)
        if prev_rel is not None:
            raise MergePathError(
                f"交付前暂存文件清单核验失败：输出路径 {prev_rel!r} 与 {rel_posix!r} 在当前文件系统上指向同一物理文件，已中止交付。"
            )
        expected_inode_to_rel[key] = rel_posix

    if disk_file_count != len(written_rels) or disk_inodes != set(expected_inode_to_rel):
        raise MergePathError(
            f"交付前暂存文件清单核验失败：预期交付 {len(written_rels)} 个文件，"
            f"暂存目录实际物理文件数为 {disk_file_count} 个，已中止交付。"
        )


def _build_merged_person_reliance_for_export(
    van_p_bytes: bytes,
    a_p_bytes: bytes,
    b_p_bytes: bytes,
    van_r_bytes: bytes | None,
    a_r_bytes: bytes | None,
    b_r_bytes: bytes | None,
    *,
    van_p_bf: gb.BinFile,
    van_r_bf: gb.BinFile | None,
    person_conflict_resolver: Callable[[dict[str, Any]], str | None],
    reliance_conflict_resolver: Callable[[dict[str, Any]], str | None],
    a_person_present: bool,
    b_person_present: bool,
    p_rel: str = "GameData/Person.bin",
    r_rel: str = "GameData/Reliance.bin",
) -> tuple[bytes, bytes | None, dict[str, Any], mmbs.BinBuildManifest, mmbs.BinBuildManifest | None]:
    """Recompute Person.bin + Reliance.bin from original inputs with independent expected manifests."""
    try:
        merged_p_bytes, merged_r_bytes, pr_info = ma.merge_person_and_reliance(
            van_p_bytes,
            a_p_bytes,
            b_p_bytes,
            van_r_bytes,
            a_r_bytes,
            b_r_bytes,
            person_conflict_resolver=person_conflict_resolver,
            reliance_conflict_resolver=reliance_conflict_resolver,
            strict_identity=True,
            enable_structural_conflicts=True,
            a_person_present=a_person_present,
            b_person_present=b_person_present,
            person_rel_path=p_rel,
            reliance_rel_path=r_rel,
            return_bin_files=True,
        )
    except ValueError as exc:
        raise MergeValidationError(f"角色与支援联合合并校验失败：{exc}") from exc

    if pr_info.get("person", {}).get("conflicts"):
        raise MergeConflictUnresolvedError(
            f"{p_rel} 仍存在未解决冲突：{pr_info['person']['conflicts'][:3]}"
        )
    if pr_info.get("reliance", {}).get("conflicts"):
        raise MergeConflictUnresolvedError(
            f"{r_rel} 仍存在未解决冲突：{pr_info['reliance']['conflicts'][:3]}"
        )

    p_bf_exp: gb.BinFile = pr_info["person"]["bin_file"]
    p_struct = pr_info["person"].get("structural") or {}
    p_omitted = _bins_structurally_equal(van_p_bf, p_bf_exp)
    p_manifest = mmbs.BinBuildManifest(
        rel_path=p_rel,
        omitted=p_omitted,
        expected_bf=copy.deepcopy(p_bf_exp),
        absent_row_keys={k: set(v) for k, v in (p_struct.get("absent_row_keys") or {}).items()},
        absent_group_names={k: set(v) for k, v in (p_struct.get("absent_group_names") or {}).items()},
        structural_tables=set(p_struct.get("structural_tables") or ()),
    )

    r_manifest: mmbs.BinBuildManifest | None = None
    if merged_r_bytes is not None and van_r_bf is not None:
        r_bf_exp: gb.BinFile = pr_info["reliance"]["bin_file"]
        r_omitted = _bins_structurally_equal(van_r_bf, r_bf_exp)
        r_manifest = mmbs.BinBuildManifest(
            rel_path=r_rel,
            omitted=r_omitted,
            expected_bf=copy.deepcopy(r_bf_exp),
        )
    return merged_p_bytes, merged_r_bytes, pr_info, p_manifest, r_manifest




@dataclass
class _PreparedMergeBuild:
    """Shared in-memory merge build produced for both preflight and formal export."""

    staged_bytes: dict[str, bytes]
    staged_bins: dict[str, tuple[bytes, gb.BinFile]]
    unserializable_bins: dict[str, tuple[gb.BinFile, str]]
    staged_bin_manifests: dict[str, tuple[mmbs.BinBuildManifest, Path | None]]
    staged_dispos_absent: dict[str, dict[str, set[int]]]
    staged_dispos_three_way: dict[str, tuple[bytes, bytes, bytes, bool, bool]]
    staged_new_dispos_bytes: dict[str, bytes]
    staged_vanilla_bins: dict[str, gb.BinFile]
    staged_msbt: dict[str, tuple[mmm.MsbtBuildResult, Path | None]]
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]]
    staged_faces: dict[str, tuple[mmf.FaceBuildResult, Path | None]]
    staged_icons: dict[str, tuple[mmi.IconBuildResult, Path | None]]
    staged_resources: list[str]
    reverted_paths: list[str]
    actual_person_slot_remaps: dict[str, dict[str, int]]
    abandoned_ids: dict[str, set[str]]
    auto_merged: int
    van_index: mm_inputs._VanillaPathIndex
    output_origins: dict[str, str] = field(default_factory=dict)
    msbt_warnings: list[tuple[str, str]] = field(default_factory=list)


def _collect_plan_and_choice_issues(
    plan: MergePlan,
    choices: dict[str, str],
) -> list[mmpf.PreflightIssue]:
    """Collect ALL plan blockers, unknown conflict IDs, invalid choices, and unresolved conflicts."""
    issues: list[mmpf.PreflightIssue] = []
    seq = 0

    for b in plan.blockers:
        seq += 1
        issues.append(
            mmpf.PreflightIssue(
                issue_id=f"plan_blk:{seq}",
                category=mmpf.CAT_PLAN_BLOCKER,
                severity=mmpf.SEV_BLOCKER,
                stage=mmpf.STAGE_PLAN,
                rel_path=b.rel_path,
                table=b.table,
                group=b.group,
                object_key=b.row_key,
                object_display=b.row_display or b.row_key,
                field=b.field,
                field_display=b.field_display,
                reason=f"[{b.rel_path}] {b.reason}",
                candidate_item_ids=(b.item_id,) if b.item_id else (),
                locate_file_path=b.rel_path,
                suggestion="当前版本不支持强制忽略阻断项，请先修复对应源 Mod 或基线问题后重新分析。",
                export_line=f"[{b.rel_path}] {b.reason}",
            )
        )

    extra_cids = [cid for cid in choices if cid not in plan.conflicts]
    for ecid in extra_cids:
        seq += 1
        issues.append(
            mmpf.PreflightIssue(
                issue_id=f"plan_extra:{seq}",
                category=mmpf.CAT_UNKNOWN_CONFLICT_ID,
                severity=mmpf.SEV_ERROR,
                stage=mmpf.STAGE_DECISION,
                rel_path="",
                object_key=str(ecid),
                reason=f"存在不属于当前分析计划的冲突决策 ID：{ecid}",
                suggestion="请移除不属于当前计划的过期决策，或重新加载对应分析计划。",
                export_line=str(ecid),
            )
        )

    for cid, citem in plan.conflicts.items():
        ch = choices.get(cid)
        if ch is None:
            seq += 1
            issues.append(
                mmpf.PreflightIssue(
                    issue_id=f"plan_unres:{seq}",
                    category=mmpf.CAT_UNRESOLVED_CONFLICT,
                    severity=mmpf.SEV_UNRESOLVED,
                    stage=mmpf.STAGE_DECISION,
                    rel_path=citem.rel_path,
                    table=citem.table,
                    group=citem.group,
                    object_key=citem.row_key,
                    object_display=citem.row_display or citem.row_key,
                    field=citem.field,
                    field_display=citem.field_display,
                    reason=f"冲突尚未选择处理方式：{citem.rel_path} [{citem.row_display}.{citem.field_display}]",
                    candidate_conflict_ids=(cid,),
                    locate_file_path=citem.rel_path,
                    current_choices=((cid, "未选"),),
                    suggestion=(
                        "可点击「定位」跳回该冲突并选择 采用 A / 采用 B / 恢复原版（不保留新增）。"
                        if (citem.table == RESOURCE_TABLE_NAME and citem.base_absent)
                        else "可点击「定位」跳回该冲突并选择 采用 A / 采用 B / 恢复原版。"
                    ),
                    export_line=f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]",
                )
            )
        elif not _is_valid_choice(ch):
            seq += 1
            issues.append(
                mmpf.PreflightIssue(
                    issue_id=f"plan_inv:{seq}",
                    category=mmpf.CAT_INVALID_CHOICE,
                    severity=mmpf.SEV_ERROR,
                    stage=mmpf.STAGE_DECISION,
                    rel_path=citem.rel_path,
                    table=citem.table,
                    group=citem.group,
                    object_key=citem.row_key,
                    object_display=citem.row_display or citem.row_key,
                    field=citem.field,
                    field_display=citem.field_display,
                    raw_ref_value=repr(ch),
                    reason=f"冲突存在非法选择值（仅允许 A / B / BASE）：{citem.rel_path} [{citem.row_display}.{citem.field_display}]={ch!r}",
                    candidate_conflict_ids=(cid,),
                    locate_file_path=citem.rel_path,
                    current_choices=((cid, repr(ch)),),
                    suggestion="请将该冲突改选为 A、B 或 BASE 后重试。",
                    export_line=f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]={ch!r}",
                )
            )
    return issues


def _raise_for_plan_and_choice_issues(plan: MergePlan, choices: dict[str, str]) -> None:
    """Enforce exact legacy exception types, ordering, and message format for `export_merge`."""
    if plan.blocker_count > 0:
        preview = "\n".join(f"• [{b.rel_path}] {b.reason}" for b in plan.blockers[:8])
        raise MergeBlockedError(
            f"当前存在 {plan.blocker_count} 个阻断项，无法导出：\n{preview}"
        )

    extra_cids = [cid for cid in choices if cid not in plan.conflicts]
    if extra_cids:
        raise MergeConflictUnresolvedError(
            f"存在不属于当前分析计划的冲突决策（共 {len(extra_cids)} 项）：" + "；".join(str(x) for x in extra_cids[:3])
        )

    unresolved: list[str] = []
    invalid_choices: list[str] = []
    for cid, citem in plan.conflicts.items():
        ch = choices.get(cid)
        if ch is None:
            unresolved.append(f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]")
        elif not _is_valid_choice(ch):
            invalid_choices.append(f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]={ch!r}")
    if invalid_choices:
        raise MergeConflictUnresolvedError(
            "存在非法的冲突选择值（仅允许 A / B / BASE）：" + "；".join(invalid_choices[:5])
        )
    if unresolved:
        raise MergeConflictUnresolvedError(
            f"尚有 {len(unresolved)} 项冲突未解决，无法导出：" + "；".join(unresolved[:5])
        )


def _collect_input_drift_issues(
    plan: MergePlan,
    romfs_root: Path | None,
) -> list[mmpf.PreflightIssue]:
    """Check `romfs_root` consistency and on-disk input digests against `plan` using structured drift records."""
    issues: list[mmpf.PreflightIssue] = []
    if romfs_root is not None and not mm_inputs._same_optional_root(Path(romfs_root), plan.romfs_root):
        msg = "参数指定的只读 RomFS 目录与分析阶段不一致，禁止静默切换来源，请重新点击「分析」。"
        issues.append(
            mmpf.PreflightIssue(
                issue_id="input_romfs_mismatch:1",
                category=mmpf.CAT_ROMFS_MISMATCH,
                severity=mmpf.SEV_BLOCKER,
                stage=mmpf.STAGE_INPUT,
                rel_path="",
                locate_file_path="",
                reason=msg,
                drift_source="romfs",
                drift_kind="romfs_mismatch",
                suggestion="请重新点击「分析」以绑定新的只读 RomFS 来源。",
                export_line=msg,
            )
        )
        return issues

    if mm_inputs.verify_inputs_unchanged is mm_inputs._ORIG_VERIFY_INPUTS_UNCHANGED:
        records = mm_inputs._verify_inputs_unchanged_structured(plan)
    else:
        records = [
            mmpf.InputDriftRecord(source="unknown", rel_path="", change_kind="modified", message=str(m))
            for m in mm_inputs.verify_inputs_unchanged(plan)
        ]
    for idx, rec in enumerate(records, 1):
        loc_p = rec.rel_path if (rec.rel_path and rec.rel_path in plan.files) else ""
        issues.append(
            mmpf.PreflightIssue(
                issue_id=f"input_drift:{idx}",
                category=mmpf.CAT_INPUT_DRIFT,
                severity=mmpf.SEV_BLOCKER,
                stage=mmpf.STAGE_INPUT,
                rel_path=rec.rel_path,
                locate_file_path=loc_p,
                reason=rec.message,
                drift_source=rec.source,
                drift_kind=rec.change_kind,
                suggestion="磁盘输入自分析后已发生变化，请重新点击「分析」后再预检或导出。",
                export_line=rec.message,
            )
        )
    return issues


def _raise_for_input_drifts(plan: MergePlan, romfs_root: Path | None) -> None:
    """Enforce exact legacy `MergeStaleInputError` checks for `export_merge`."""
    if romfs_root is not None and not mm_inputs._same_optional_root(Path(romfs_root), plan.romfs_root):
        raise MergeStaleInputError(
            "导出参数指定的只读 RomFS 目录与分析阶段不一致，禁止静默切换来源，请重新点击「分析」后再导出。"
        )
    drifts = mm_inputs.verify_inputs_unchanged(plan)
    if drifts:
        preview = "\n".join(f"• {d}" for d in drifts[:8])
        if len(drifts) > 8:
            preview += f"\n…等共 {len(drifts)} 处输入变化"
        raise MergeStaleInputError(
            f"检测到输入文件自分析后已发生变化，请重新点击「分析」后再导出：\n{preview}"
        )


def _build_resource_for_export(
    rel_posix: str,
    fp: FilePlan,
    plan: MergePlan,
    choices: dict[str, str],
    van_index: mm_inputs._VanillaPathIndex,
    consumed_resource_cids: set[str],
) -> tuple[bytes | None, bool]:
    """Resolve one plain RomFS resource file against frozen digests, returning `(blob_or_none, omitted)`."""
    a_disk_p = mm_inputs._mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel_posix)
    b_disk_p = mm_inputs._mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel_posix)

    def _read_and_verify(path: Path, expected: FileDigest | None, side_lbl: str) -> bytes:
        try:
            blob = path.read_bytes()
        except OSError as exc:
            raise MergeStaleInputError(f"读取 {side_lbl} 普通资源失败 ({rel_posix})：{exc}") from exc
        if expected is not None:
            actual_sha = hashlib.sha256(blob).hexdigest()
            if len(blob) != expected.size or actual_sha != expected.sha256:
                raise MergeStaleInputError(
                    f"普通资源内容与分析冻结摘要不一致 ({rel_posix}, {side_lbl})："
                    f"预期 {expected.size} B / {expected.sha256[:12]}，实际 {len(blob)} B / {actual_sha[:12]}"
                )
        return blob

    if fp.strategy == "choose_resource":
        cid = make_resource_conflict_id(rel_posix)
        citem = plan.conflicts.get(cid)
        if citem is None:
            raise MergeValidationError(f"普通资源冲突项缺失：{cid}")
        if cid in consumed_resource_cids:
            raise MergeValidationError(f"构建期间检测到重复消费同一普通资源冲突决策：{cid}")
        ch = choices.get(cid)
        if not _is_valid_choice(ch):
            raise MergeConflictUnresolvedError(f"普通资源冲突尚未选择有效决策：{rel_posix}")
        consumed_resource_cids.add(cid)
        rmeta = citem.resource_meta if isinstance(citem.resource_meta, dict) else {}
        if ch == CHOICE_BASE:
            return None, True
        if ch == CHOICE_A:
            exp_dig = rmeta.get("a_digest") if isinstance(rmeta.get("a_digest"), FileDigest) else plan.mod_a_files.get(rel_posix)
            if exp_dig is None:
                raise MergeValidationError(f"普通资源冲突缺少 A 侧冻结摘要：{rel_posix}")
            return _read_and_verify(a_disk_p, exp_dig, "Mod A"), False
        exp_dig = rmeta.get("b_digest") if isinstance(rmeta.get("b_digest"), FileDigest) else plan.mod_b_files.get(rel_posix)
        if exp_dig is None:
            raise MergeValidationError(f"普通资源冲突缺少 B 侧冻结摘要：{rel_posix}")
        return _read_and_verify(b_disk_p, exp_dig, "Mod B"), False

    if fp.strategy in ("copy_a", "copy_same"):
        exp_dig = plan.mod_a_files.get(rel_posix)
        if exp_dig is None:
            raise MergeValidationError(f"自动复制普通资源缺少 Mod A 冻结摘要：{rel_posix}")
        if fp.strategy == "copy_same" and rel_posix in plan.mod_b_files:
            b_dig = plan.mod_b_files[rel_posix]
            if exp_dig.size != b_dig.size or exp_dig.sha256 != b_dig.sha256:
                raise MergeValidationError(f"copy_same 普通资源 A/B 冻结摘要不一致：{rel_posix}")
        blob = _read_and_verify(a_disk_p, exp_dig, "Mod A")
    elif fp.strategy == "copy_b":
        exp_dig = plan.mod_b_files.get(rel_posix)
        if exp_dig is None:
            raise MergeValidationError(f"自动复制普通资源缺少 Mod B 冻结摘要：{rel_posix}")
        blob = _read_and_verify(b_disk_p, exp_dig, "Mod B")
    else:
        raise MergeBlockedError(f"资源文件 {rel_posix} 无法导出（策略：{fp.strategy}）")

    frozen_van = plan.vanilla_files.get(rel_posix)
    v_state, vp, v_err = mm_inputs._probe_vanilla_file_strict(
        plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index
    )
    if v_state == "error":
        raise MergeStaleInputError(f"原版普通资源路径异常或不可读 ({rel_posix})：{v_err}")
    if frozen_van is not None:
        if v_state != "present" or vp is None:
            raise MergeStaleInputError(f"构建期间原版普通资源已缺失 ({rel_posix})")
        try:
            van_blob = vp.read_bytes()
        except OSError as exc:
            raise MergeStaleInputError(f"读取原版普通资源失败 ({rel_posix})：{exc}") from exc
        van_sha = hashlib.sha256(van_blob).hexdigest()
        if len(van_blob) != frozen_van.size or van_sha != frozen_van.sha256:
            raise MergeStaleInputError(
                f"构建期间原版普通资源内容与分析冻结摘要不一致 ({rel_posix})："
                f"预期 {frozen_van.size} B / {frozen_van.sha256[:12]}，实际 {len(van_blob)} B / {van_sha[:12]}"
            )
        if frozen_van.size == exp_dig.size and frozen_van.sha256 == exp_dig.sha256:
            raise MergeValidationError(
                f"普通资源计划异常：策略 {fp.strategy} 的冻结摘要与原版一致，不应静默省略 ({rel_posix})"
            )
    elif v_state == "present":
        raise MergeStaleInputError(f"构建期间原版基线新增了可比普通资源 ({rel_posix})")
    return blob, False


def verify_resource_choices_readback(
    plan: MergePlan,
    choices: dict[str, str],
    stage_romfs: Path,
    written_rels: list[str],
) -> None:
    """Independently verify staged plain RomFS resource files against frozen digests and choices."""
    written_set = set(written_rels)
    written_ancestor_dirs: set[str] = set()
    for wrel in written_rels:
        parts = tuple(p for p in wrel.split("/") if p)
        if len(parts) >= 2:
            norm_parts = tuple(_normalize_output_path_segment_key(p) for p in parts)
            for i in range(1, len(norm_parts)):
                written_ancestor_dirs.add("/".join(norm_parts[:i]))

    def _assert_absent_or_legal_parent(rel_posix: str, label: str) -> None:
        staged_p = stage_romfs / rel_posix
        try:
            st = os.lstat(staged_p)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as exc:
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：无法检查暂存路径 {rel_posix}（{exc}）"
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：检测到符号链接残留 {rel_posix}"
            )
        if stat.S_ISREG(st.st_mode):
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：不应写出但检测到残留文件 {rel_posix}"
            )
        if stat.S_ISDIR(st.st_mode):
            norm_rel = "/".join(
                _normalize_output_path_segment_key(p) for p in rel_posix.split("/") if p
            )
            if norm_rel in written_ancestor_dirs:
                return
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：检测到意外残留目录 {rel_posix}"
            )
        raise MergeValidationError(
            f"普通资源回读核对失败（{label}）：检测到非常规残留条目 {rel_posix}"
        )

    def _assert_matches_digest(rel_posix: str, expected: FileDigest, label: str) -> None:
        staged_p = stage_romfs / rel_posix
        try:
            st = os.lstat(staged_p)
        except OSError as exc:
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：暂存文件缺失或不可读取 {rel_posix}（{exc}）"
            ) from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：暂存路径不是普通文件 {rel_posix}"
            )
        try:
            disk_bytes = staged_p.read_bytes()
        except OSError as exc:
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：读取暂存文件失败 {rel_posix}（{exc}）"
            ) from exc
        actual_sha = hashlib.sha256(disk_bytes).hexdigest()
        if len(disk_bytes) != expected.size or actual_sha != expected.sha256:
            raise MergeValidationError(
                f"普通资源回读核对失败（{label}）：{rel_posix} "
                f"预期={expected.size} B/{expected.sha256}，"
                f"实际={len(disk_bytes)} B/{actual_sha}"
            )

    for cid, citem in sorted(plan.conflicts.items()):
        if citem.table != RESOURCE_TABLE_NAME:
            continue
        rmeta = citem.resource_meta
        if not isinstance(rmeta, dict):
            raise MergeValidationError(f"普通资源回读核对失败：缺少冻结三方元数据 ({citem.rel_path})")
        rel_posix = citem.rel_path
        ch = choices.get(cid)
        if ch == CHOICE_BASE:
            if rel_posix in written_set:
                raise MergeValidationError(
                    f"普通资源回读核对失败（选择 BASE）：不应写出但出现在写入清单中 ({rel_posix})"
                )
            _assert_absent_or_legal_parent(rel_posix, "选择 BASE")
        elif ch in (CHOICE_A, CHOICE_B):
            dig_key = "a_digest" if ch == CHOICE_A else "b_digest"
            exp_dig = rmeta.get(dig_key)
            if not isinstance(exp_dig, FileDigest):
                raise MergeValidationError(
                    f"普通资源回读核对失败：缺少 {ch} 侧冻结摘要 ({rel_posix})"
                )
            if rel_posix not in written_set:
                raise MergeValidationError(
                    f"普通资源回读核对失败（选择 {ch}）：预期应写出但未写入清单 ({rel_posix})"
                )
            _assert_matches_digest(rel_posix, exp_dig, f"选择 {ch}")
        else:
            raise MergeValidationError(f"普通资源回读核对失败：无效选择 {ch!r} ({rel_posix})")

    for rel_posix, fp in sorted(plan.files.items()):
        if fp.category != "resource" or fp.strategy not in ("copy_a", "copy_b", "copy_same"):
            continue
        exp_dig = (
            plan.mod_b_files.get(rel_posix)
            if fp.strategy == "copy_b"
            else plan.mod_a_files.get(rel_posix)
        )
        if exp_dig is None:
            raise MergeValidationError(f"普通资源回读核对失败：缺少冻结摘要 ({rel_posix})")
        if rel_posix not in written_set:
            raise MergeValidationError(
                f"普通资源回读核对失败（自动 {fp.strategy}）：预期应写出但被错误省略 ({rel_posix})"
            )
        _assert_matches_digest(rel_posix, exp_dig, f"自动 {fp.strategy}")


def _prepare_merge_outputs(
    plan: MergePlan,
    choices: dict[str, str],
    *,
    cancel_event: Any | None = None,
    for_export: bool = True,
) -> _PreparedMergeBuild:
    """Build all merged outputs in memory, verify decision consumption and path collisions.

    Shared identically by both `preflight_merge` (`for_export=False`) and `export_merge`
    (`for_export=True`). Never touches any export target directory or creates temp/staging files.
    """
    def _check_cancelled() -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            msg = (
                "合并导出已取消，未向目标目录写入文件。"
                if for_export
                else "导出前预检已取消，未执行任何写入。"
            )
            raise MergeCancelledError(msg)

    van_index = mm_inputs._VanillaPathIndex(plan.vanilla_root, plan.vanilla_gamedata)
    consumed_bin_cids: set[str] = set()
    expected_bin_cids = {
        cid
        for cid, citem in plan.conflicts.items()
        if citem.table not in ("MSBT", "地形", "头像", "图标", RESOURCE_TABLE_NAME)
    }
    consumed_resource_cids: set[str] = set()
    expected_resource_cids = {
        cid
        for cid, citem in plan.conflicts.items()
        if citem.table == RESOURCE_TABLE_NAME
    }

    def _make_resolver(rel_path: str) -> Callable[[dict[str, Any]], str | None]:
        def _resolve(cdict: dict[str, Any]) -> str | None:
            if cdict.get("conflict_kind") == "dispos":
                cid = str(cdict.get("conflict_id") or "")
            elif cdict.get("conflict_kind") == "bin_struct":
                obj_kind = str(cdict.get("object_kind") or "row")
                raw_key = str(cdict.get("row", "") or cdict.get("group", ""))
                cid = mmbs.make_struct_conflict_id(
                    rel_path,
                    str(cdict.get("table", "")),
                    str(cdict.get("group", "")),
                    obj_kind,
                    raw_key,
                )
            else:
                cid = make_conflict_id(
                    rel_path,
                    str(cdict.get("table", "")),
                    str(cdict.get("group", "")),
                    str(cdict.get("row_id", "")),
                    str(cdict.get("field", "")),
                )
            if cid not in plan.conflicts:
                return None
            if cid in consumed_bin_cids:
                raise MergeValidationError(f"重算期间检测到重复消费同一冲突决策：{cid}")
            ch = choices.get(cid)
            if _is_valid_choice(ch):
                consumed_bin_cids.add(cid)
                return ch
            return None
        return _resolve

    # Collect abandoned newly-added IDs (resolved to BASE when base_absent) for cross-file reference checks
    abandoned_ids: dict[str, set[str]] = {}
    for cid, citem in plan.conflicts.items():
        smeta = citem.struct_meta
        if not isinstance(smeta, dict):
            continue
        ch = choices.get(cid)
        if smeta.get("base_state") == "absent" and ch == CHOICE_BASE:
            raw_k = str(smeta.get("raw_key") or citem.row_key)
            low_p = citem.rel_path.lower()
            if low_p in ("gamedata/item.bin", "gamedata/item_p0.bin", "gamedata/item_p1.bin") and citem.table == "アイテム":
                abandoned_ids.setdefault("IID", set()).add(raw_k)
            elif low_p == "gamedata/job.bin" and citem.table == "兵種":
                abandoned_ids.setdefault("JID", set()).add(raw_k)
            elif low_p == "gamedata/job.bin" and citem.table == "支援効果":
                abandoned_ids.setdefault("SUPPORT", set()).add(raw_k)
            elif low_p in ("gamedata/skill.bin", "gamedata/skill_p0.bin", "gamedata/skill_p1.bin") and citem.table == "スキル":
                abandoned_ids.setdefault("SID", set()).add(raw_k)
            elif low_p == "gamedata/person.bin" and citem.table == "個人":
                abandoned_ids.setdefault("PID", set()).add(raw_k)

    staged_bytes: dict[str, bytes] = {}
    staged_bins: dict[str, tuple[bytes, gb.BinFile]] = {}
    unserializable_bins: dict[str, tuple[gb.BinFile, str]] = {}
    staged_bin_manifests: dict[str, tuple[mmbs.BinBuildManifest, Path | None]] = {}
    staged_dispos_absent: dict[str, dict[str, set[int]]] = {}
    staged_dispos_three_way: dict[str, tuple[bytes, bytes, bytes, bool, bool]] = {}
    staged_new_dispos_bytes: dict[str, bytes] = {}
    staged_vanilla_bins: dict[str, gb.BinFile] = {}
    staged_msbt: dict[str, tuple[mmm.MsbtBuildResult, Path | None]] = {}
    msbt_warnings: list[tuple[str, str]] = []
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]] = {}
    staged_faces: dict[str, tuple[mmf.FaceBuildResult, Path | None]] = {}
    staged_icons: dict[str, tuple[mmi.IconBuildResult, Path | None]] = {}
    staged_resources: list[str] = []
    reverted_paths: list[str] = []
    actual_person_slot_remaps: dict[str, dict[str, int]] = {}
    output_origins: dict[str, str] = {}

    def _classify_fast_path_origin(fast_path: str | None, fp_item: FilePlan, rel_p: str) -> str:
        if fast_path == CHOICE_A:
            if fp_item.strategy == "copy_same" and rel_p in plan.mod_a_files and rel_p in plan.mod_b_files:
                da = plan.mod_a_files[rel_p]
                db = plan.mod_b_files[rel_p]
                if da.size == db.size and da.sha256 == db.sha256:
                    return "whole_same"
            return "whole_a"
        if fast_path == CHOICE_B:
            return "whole_b"
        return "merged_rebuild"

    def _classify_copy_strategy_origin(strat: str) -> str:
        if strat == "copy_a":
            return "whole_a"
        if strat == "copy_b":
            return "whole_b"
        if strat == "copy_same":
            return "whole_same"
        return "unknown"

    p_rel = _find_rel_by_lower(plan.files, "gamedata/person.bin") or "GameData/Person.bin"
    r_rel = _find_rel_by_lower(plan.files, "gamedata/reliance.bin") or "GameData/Reliance.bin"
    handled: set[str] = set()

    if p_rel in plan.files or r_rel in plan.files:
        _check_cancelled()
        vp_path = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, p_rel, van_index=van_index)
        vr_path = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, r_rel, van_index=van_index)
        if vp_path is None:
            raise MergeValidationError(f"原版基线缺少 {p_rel}，无法导出角色合并结果")
        van_p_bytes = vp_path.read_bytes()
        van_p_bf = gb.read_bin(van_p_bytes)
        staged_vanilla_bins[p_rel] = van_p_bf
        a_p_bytes = (
            mm_inputs._mod_disk_path(plan.mod_a_root, plan.mod_a_files, p_rel).read_bytes()
            if p_rel in plan.mod_a_files
            else van_p_bytes
        )
        b_p_bytes = (
            mm_inputs._mod_disk_path(plan.mod_b_root, plan.mod_b_files, p_rel).read_bytes()
            if p_rel in plan.mod_b_files
            else van_p_bytes
        )

        involve_r = r_rel in plan.files
        van_r_bytes = vr_path.read_bytes() if (involve_r and vr_path is not None) else None
        van_r_bf = gb.read_bin(van_r_bytes) if van_r_bytes is not None else None
        if van_r_bf is not None:
            staged_vanilla_bins[r_rel] = van_r_bf
        a_r_bytes = (
            mm_inputs._mod_disk_path(plan.mod_a_root, plan.mod_a_files, r_rel).read_bytes()
            if (involve_r and r_rel in plan.mod_a_files)
            else van_r_bytes
        )
        b_r_bytes = (
            mm_inputs._mod_disk_path(plan.mod_b_root, plan.mod_b_files, r_rel).read_bytes()
            if (involve_r and r_rel in plan.mod_b_files)
            else van_r_bytes
        )

        merged_p_bytes, merged_r_bytes, pr_info, p_manifest, r_manifest = _build_merged_person_reliance_for_export(
            van_p_bytes,
            a_p_bytes,
            b_p_bytes,
            van_r_bytes,
            a_r_bytes,
            b_r_bytes,
            van_p_bf=van_p_bf,
            van_r_bf=van_r_bf,
            person_conflict_resolver=_make_resolver(p_rel),
            reliance_conflict_resolver=_make_resolver(r_rel),
            a_person_present=(p_rel in plan.mod_a_files),
            b_person_present=(p_rel in plan.mod_b_files),
            p_rel=p_rel,
            r_rel=r_rel,
        )
        actual_person_slot_remaps = dict(pr_info.get("slot_remaps") or {})

        if p_rel in plan.files:
            gv.verify_raw_bin_bytes(merged_p_bytes)
            mp_bf = gb.read_bin(merged_p_bytes)
            if for_export:
                staged_bin_manifests[p_rel] = (p_manifest, vp_path)
            if p_manifest.omitted:
                reverted_paths.append(p_rel)
            else:
                staged_bytes[p_rel] = merged_p_bytes
                output_origins[p_rel] = "merged_rebuild"
                staged_bins[p_rel] = (merged_p_bytes, mp_bf)
            handled.add(p_rel)

        if involve_r and merged_r_bytes is not None and van_r_bf is not None and r_manifest is not None:
            gv.verify_raw_bin_bytes(merged_r_bytes)
            mr_bf = gb.read_bin(merged_r_bytes)
            if for_export:
                staged_bin_manifests[r_rel] = (r_manifest, vr_path)
            if r_manifest.omitted:
                reverted_paths.append(r_rel)
            else:
                staged_bytes[r_rel] = merged_r_bytes
                output_origins[r_rel] = "merged_rebuild"
                staged_bins[r_rel] = (merged_r_bytes, mr_bf)
            handled.add(r_rel)

    for rel_posix, fp in sorted(plan.files.items()):
        if rel_posix in handled:
            continue
        _check_cancelled()
        a_disk_p = mm_inputs._mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel_posix)
        b_disk_p = mm_inputs._mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel_posix)
        if fp.category == "msbt":
            vp = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
            van_bytes = vp.read_bytes() if vp is not None else None
            a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else None
            b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else None
            try:
                build_res = mmm.build_merged_msbt(
                    rel_posix,
                    van_bytes,
                    a_bytes,
                    b_bytes,
                    choices,
                )
            except mmm.MsbtUnresolvedConflictError as exc:
                raise MergeConflictUnresolvedError(str(exc)) from exc
            except mmm.MsbtBlockError as exc:
                raise MergeBlockedError(str(exc)) from exc
            except Exception as exc:
                raise MergeValidationError(f"构建合并 MSBT 失败 ({rel_posix})：{exc}") from exc
            if build_res.passthrough_warnings:
                for pw in build_res.passthrough_warnings:
                    msbt_warnings.append((rel_posix, pw))
            if for_export:
                staged_msbt[rel_posix] = (build_res, vp)
            if build_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert build_res.zst_bytes is not None
                staged_bytes[rel_posix] = build_res.zst_bytes
                output_origins[rel_posix] = _classify_fast_path_origin(
                    build_res.used_source_fast_path, fp, rel_posix
                )
            continue

        if fp.category == "terrain":
            vp = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
            van_bytes = vp.read_bytes() if vp is not None else None
            a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else None
            b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else None
            try:
                t_res = mmt.build_merged_terrain(
                    rel_posix,
                    van_bytes,
                    a_bytes,
                    b_bytes,
                    choices,
                )
            except mmt.TerrainUnresolvedConflictError as exc:
                raise MergeConflictUnresolvedError(str(exc)) from exc
            except mmt.TerrainBlockError as exc:
                raise MergeBlockedError(str(exc)) from exc
            except Exception as exc:
                raise MergeValidationError(f"构建合并地形失败 ({rel_posix})：{exc}") from exc
            staged_terrains[rel_posix] = (t_res, vp)
            if t_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert t_res.json_bytes is not None
                staged_bytes[rel_posix] = t_res.json_bytes
                output_origins[rel_posix] = _classify_fast_path_origin(
                    t_res.used_source_fast_path, fp, rel_posix
                )
            continue

        if fp.category == "face":
            base_rec = plan.face_baseline_records.get(rel_posix)
            if base_rec is None:
                raise MergeStaleInputError(f"缺少头像包 {rel_posix} 的分析基线记录，请重新点击「分析」后再导出")
            if base_rec.tier == "error":
                raise MergeBlockedError(base_rec.error or f"头像包 {rel_posix} 基线来源异常")
            vp = base_rec.resolved_path if base_rec.exists else None
            van_bytes = vp.read_bytes() if vp is not None else None
            a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else None
            b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else None
            try:
                f_res = mmf.build_merged_face_arc(
                    rel_posix,
                    van_bytes,
                    a_bytes,
                    b_bytes,
                    choices,
                )
            except mmf.FaceUnresolvedConflictError as exc:
                raise MergeConflictUnresolvedError(str(exc)) from exc
            except mmf.FaceBlockError as exc:
                raise MergeBlockedError(str(exc)) from exc
            except Exception as exc:
                raise MergeValidationError(f"构建合并头像包失败 ({rel_posix})：{exc}") from exc
            if for_export:
                staged_faces[rel_posix] = (f_res, vp)
            if f_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert f_res.zst_bytes is not None
                staged_bytes[rel_posix] = f_res.zst_bytes
                output_origins[rel_posix] = _classify_fast_path_origin(
                    f_res.used_source_fast_path, fp, rel_posix
                )
            continue

        if fp.category == "icon":
            base_rec = plan.icon_baseline_records.get(rel_posix)
            if base_rec is None:
                raise MergeStaleInputError(f"缺少图标包 {rel_posix} 的分析基线记录，请重新点击「分析」后再导出")
            if base_rec.tier == "error":
                raise MergeBlockedError(base_rec.error or f"图标包 {rel_posix} 基线来源异常")
            vp = base_rec.resolved_path if base_rec.exists else None
            van_bytes = vp.read_bytes() if vp is not None else None
            a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else None
            b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else None
            try:
                i_res = mmi.build_merged_icon_arc(
                    rel_posix,
                    van_bytes,
                    a_bytes,
                    b_bytes,
                    choices,
                )
            except mmi.IconUnresolvedConflictError as exc:
                raise MergeConflictUnresolvedError(str(exc)) from exc
            except mmi.IconBlockError as exc:
                raise MergeBlockedError(str(exc)) from exc
            except Exception as exc:
                raise MergeValidationError(f"构建合并图标包失败 ({rel_posix})：{exc}") from exc
            staged_icons[rel_posix] = (i_res, vp)
            if i_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert i_res.zst_bytes is not None
                staged_bytes[rel_posix] = i_res.zst_bytes
                output_origins[rel_posix] = _classify_fast_path_origin(
                    i_res.used_source_fast_path, fp, rel_posix
                )
            continue

        if fp.category == "resource":
            res_blob, res_omitted = _build_resource_for_export(
                rel_posix,
                fp,
                plan,
                choices,
                van_index,
                consumed_resource_cids,
            )
            staged_resources.append(rel_posix)
            if res_omitted:
                reverted_paths.append(rel_posix)
            else:
                assert res_blob is not None
                staged_bytes[rel_posix] = res_blob
                if fp.strategy == "choose_resource":
                    r_ch = choices.get(make_resource_conflict_id(rel_posix))
                    output_origins[rel_posix] = "whole_a" if r_ch == CHOICE_A else "whole_b"
                else:
                    output_origins[rel_posix] = _classify_copy_strategy_origin(fp.strategy)
            continue

        # Regular GameData/**/*.bin
        if not fp.in_vanilla:
            if fp.strategy in ("copy_a", "copy_same"):
                blob = a_disk_p.read_bytes()
            elif fp.strategy == "copy_b":
                blob = b_disk_p.read_bytes()
            else:
                raise MergeBlockedError(f"无原版数据表 {rel_posix} 无法导出（策略：{fp.strategy}）")
            gv.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)
            if mmd.is_dispos_rel_path(rel_posix):
                d_tbl, d_blks = mmd.validate_dispos_bin_structure(bf, "新增文件", rel_posix)
                if d_tbl is None or d_blks:
                    reason_txt = str(d_blks[0]["reason"]) if d_blks else "缺少「配置」表"
                    raise MergeBlockedError(reason_txt)
                if not mmd.dispos_indices_valid(bf):
                    raise MergeBlockedError(
                        f"新增 Dispos 文件 {rel_posix} 存在非法或重复的分组/行容器索引 idx，已阻断"
                    )
                if for_export:
                    staged_new_dispos_bytes[rel_posix] = blob
            staged_bytes[rel_posix] = blob
            output_origins[rel_posix] = _classify_copy_strategy_origin(fp.strategy)
            staged_bins[rel_posix] = (blob, bf)
            continue

        vp = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
        if vp is None:
            raise MergeStaleInputError(f"原版基线文件已缺失：{rel_posix}")
        van_bytes = vp.read_bytes()
        van_bf = gb.read_bin(van_bytes)
        staged_vanilla_bins[rel_posix] = van_bf

        use_copy_fastpath = False
        fast_blob: bytes | None = None
        fast_bf: gb.BinFile | None = None
        if fp.strategy in ("copy_a", "copy_b", "copy_same") and fp.conflict_count == 0:
            src_p = b_disk_p if fp.strategy == "copy_b" else a_disk_p
            fast_blob = src_p.read_bytes()
            gv.verify_raw_bin_bytes(fast_blob)
            fast_bf = gb.read_bin(fast_blob)
            if mmd.is_dispos_rel_path(rel_posix):
                use_copy_fastpath = mmd.dispos_indices_valid(fast_bf)
            else:
                use_copy_fastpath = mmbs.bin_structural_indices_valid(rel_posix, fast_bf)

        if use_copy_fastpath and fast_blob is not None and fast_bf is not None:
            blob = fast_blob
            bf = fast_bf
            if for_export:
                abs_rows: dict[str, set[str]] = {}
                abs_grps: dict[str, set[str]] = {}
                s_tbls: set[str] = set()
                if mmd.is_dispos_rel_path(rel_posix):
                    s_tbls.add(mmd.DISPOS_TABLE_NAME)
                    vt_d = van_bf.table(mmd.DISPOS_TABLE_NAME)
                    mt_d = bf.table(mmd.DISPOS_TABLE_NAME)
                    disp_abs: dict[str, set[int]] = {}
                    if vt_d is not None and mt_d is not None:
                        mt_gmap = {g.name: g for g in mt_d.groups}
                        for vg in vt_d.groups:
                            mg = mt_gmap.get(vg.name)
                            v_ers = {int(r.excel_row) for r in vg.rows}
                            m_ers = {int(r.excel_row) for r in mg.rows} if mg is not None else set()
                            gone = v_ers - m_ers
                            if gone:
                                disp_abs[vg.name] = gone
                    staged_dispos_absent[rel_posix] = disp_abs
                    raw_a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else van_bytes
                    raw_b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else van_bytes
                    staged_dispos_three_way[rel_posix] = (
                        van_bytes, raw_a_bytes, raw_b_bytes, rel_posix in plan.mod_a_files, rel_posix in plan.mod_b_files
                    )
                for vt in van_bf.tables:
                    mt_t = bf.table(vt.name)
                    if mt_t is None:
                        continue
                    if mmbs.is_struct_row_scope(rel_posix, vt.name):
                        s_tbls.add(vt.name)
                        diff_k = {r.key for r in vt.rows if r.key} - {r.key for r in mt_t.rows if r.key}
                        if diff_k:
                            abs_rows[vt.name] = diff_k
                    elif mmbs.is_struct_group_scope(rel_posix, vt.name):
                        s_tbls.add(vt.name)
                        diff_g = {g.name for g in vt.groups if g.name} - {g.name for g in mt_t.groups if g.name}
                        if diff_g:
                            abs_grps[vt.name] = diff_g
            omitted = _bins_structurally_equal(van_bf, bf)
            if for_export:
                b_manifest = mmbs.BinBuildManifest(
                    rel_path=rel_posix,
                    omitted=omitted,
                    expected_bf=copy.deepcopy(bf),
                    absent_row_keys=abs_rows,
                    absent_group_names=abs_grps,
                    structural_tables=s_tbls,
                    renumbered_indices=True,
                )
                staged_bin_manifests[rel_posix] = (b_manifest, vp)
            if omitted:
                reverted_paths.append(rel_posix)
            else:
                staged_bytes[rel_posix] = blob
                output_origins[rel_posix] = _classify_copy_strategy_origin(fp.strategy)
                staged_bins[rel_posix] = (blob, bf)
        else:
            raw_a_bytes = a_disk_p.read_bytes() if rel_posix in plan.mod_a_files else van_bytes
            raw_b_bytes = b_disk_p.read_bytes() if rel_posix in plan.mod_b_files else van_bytes
            builder_van_bf = gb.read_bin(van_bytes)
            a_bf = gb.read_bin(raw_a_bytes)
            b_bf = gb.read_bin(raw_b_bytes)
            disp_abs_out: dict[str, set[int]] = {}
            blob, bf, b_manifest, write_err = _build_merged_bin_for_export(
                rel_posix,
                builder_van_bf,
                a_bf,
                b_bf,
                conflict_resolver=_make_resolver(rel_posix),
                a_file_present=(rel_posix in plan.mod_a_files),
                b_file_present=(rel_posix in plan.mod_b_files),
                dispos_absent_out=disp_abs_out if (for_export and mmd.is_dispos_rel_path(rel_posix)) else None,
            )
            if write_err is not None:
                unserializable_bins[rel_posix] = (bf, write_err)
            else:
                if for_export:
                    staged_bin_manifests[rel_posix] = (b_manifest, vp)
                    if mmd.is_dispos_rel_path(rel_posix):
                        staged_dispos_absent[rel_posix] = disp_abs_out
                        staged_dispos_three_way[rel_posix] = (
                            van_bytes, raw_a_bytes, raw_b_bytes, rel_posix in plan.mod_a_files, rel_posix in plan.mod_b_files
                        )
                if b_manifest.omitted:
                    reverted_paths.append(rel_posix)
                else:
                    staged_bytes[rel_posix] = blob
                    output_origins[rel_posix] = "merged_rebuild"
                    staged_bins[rel_posix] = (blob, bf)

    # Verify every expected BIN conflict decision was consumed exactly once (catches missed conflicts)
    missed_bin_cids = sorted(expected_bin_cids - consumed_bin_cids)
    if missed_bin_cids:
        raise MergeValidationError(
            f"重算期间存在 {len(missed_bin_cids)} 项 BIN 冲突决策未被消费（分析计划与重算不一致）：{missed_bin_cids[:3]}"
        )
    missed_res_cids = sorted(expected_resource_cids - consumed_resource_cids)
    if missed_res_cids:
        raise MergeValidationError(
            f"重算期间存在 {len(missed_res_cids)} 项普通资源冲突决策未被消费（分析计划与重算不一致）：{missed_res_cids[:3]}"
        )

    # Check illegal top-level `romfs` paths and case/Unicode-equivalent collisions across outputs
    illegal_romfs = _detect_illegal_top_level_romfs_paths(staged_bytes.keys())
    path_collisions = _detect_staged_output_path_collisions(staged_bytes.keys())
    path_issues: list[tuple[str, str, str]] = [
        ("top_level_romfs", p, "") for p in illegal_romfs
    ] + path_collisions
    if path_issues:
        first_kind, p1, p2 = path_issues[0]
        if first_kind == "top_level_romfs":
            msg = f"检测到非法顶层 romfs 路径（将形成双层 romfs/romfs 结构）：{p1!r}"
        elif first_kind == "file_dir_collision":
            msg = f"输出路径存在文件与目录同名冲突：{p1!r} 与 {p2!r}"
        elif first_kind == "unicode_collision":
            msg = f"输出路径存在 Unicode 等价路径冲突：{p1!r} 与 {p2!r}"
        else:
            msg = f"输出路径存在大小写冲突：{p1!r} 与 {p2!r}"
        if len(path_issues) > 1:
            msg += f"（等共 {len(path_issues)} 处路径问题）"
        err = MergePathError(msg)
        err.collisions = tuple(path_issues)  # type: ignore[attr-defined]
        raise err

    eff_items_export, _eff_f_export, _eff_r_export = build_effective_items_for_choices(plan, choices)
    eff_auto_export = sum(1 for it in eff_items_export if it.kind == "auto")

    return _PreparedMergeBuild(
        staged_bytes=staged_bytes,
        staged_bins=staged_bins,
        unserializable_bins=unserializable_bins,
        staged_bin_manifests=staged_bin_manifests,
        staged_dispos_absent=staged_dispos_absent,
        staged_dispos_three_way=staged_dispos_three_way,
        staged_new_dispos_bytes=staged_new_dispos_bytes,
        staged_vanilla_bins=staged_vanilla_bins,
        staged_msbt=staged_msbt,
        staged_terrains=staged_terrains,
        staged_faces=staged_faces,
        staged_icons=staged_icons,
        staged_resources=staged_resources,
        reverted_paths=reverted_paths,
        actual_person_slot_remaps=actual_person_slot_remaps,
        abandoned_ids=abandoned_ids,
        auto_merged=eff_auto_export,
        van_index=van_index,
        output_origins=output_origins,
        msbt_warnings=msbt_warnings,
    )


def export_merge(
    plan: MergePlan,
    choices: dict[str, str],
    target: Path,
    *,
    romfs_root: Path | None = None,
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    """Recompute merged RomFS from original inputs with user choices, validate, readback-verify, and deliver atomically."""
    def _check_cancelled() -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise MergeCancelledError("合并导出已取消，未向目标目录写入文件。")

    _check_cancelled()

    # 1. Blocker & choice completeness checks (accept ONLY valid choices within current plan)
    _raise_for_plan_and_choice_issues(plan, choices)

    # 2. Guard against silent baseline RomFS swap & verify inputs on disk have not changed since analysis
    _raise_for_input_drifts(plan, romfs_root)

    # 3. Target directory validation (protection, overlap, G0, emptiness, no double romfs)
    eff_romfs = plan.romfs_root
    raw_dir, out_romfs, deliver_into_selected = validate_merge_export_target(
        plan,
        Path(target),
        romfs_root=eff_romfs,
    )
    raw_dir_existed = raw_dir.exists()
    orig_raw_fs_id = msb.dir_fs_id(raw_dir) if raw_dir_existed else None
    van_inodes = _collect_protected_inodes_merge(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        eff_romfs,
        vanilla_raw=plan.vanilla_raw,
        face_baseline_records=plan.face_baseline_records,
        icon_baseline_records=plan.icon_baseline_records,
    )

    # 4. Shared in-memory merge build (identical to preflight)
    prep = _prepare_merge_outputs(
        plan,
        choices,
        cancel_event=cancel_event,
        for_export=True,
    )
    van_index = prep.van_index
    staged_bytes = prep.staged_bytes
    staged_bins = prep.staged_bins
    unserializable_bins = prep.unserializable_bins
    staged_bin_manifests = prep.staged_bin_manifests
    staged_dispos_absent = prep.staged_dispos_absent
    staged_dispos_three_way = prep.staged_dispos_three_way
    staged_new_dispos_bytes = prep.staged_new_dispos_bytes
    staged_vanilla_bins = prep.staged_vanilla_bins
    staged_msbt = prep.staged_msbt
    staged_terrains = prep.staged_terrains
    staged_faces = prep.staged_faces
    staged_icons = prep.staged_icons
    reverted_paths = prep.reverted_paths
    actual_person_slot_remaps = prep.actual_person_slot_remaps
    abandoned_ids = prep.abandoned_ids

    # 5. Standalone post-merge validation (works with zero editor sessions open)
    _check_cancelled()
    val_warning_details: list[str] = []
    val_warnings = mm_validate.validate_merged_outputs_standalone(
        plan,
        staged_bins,
        staged_terrains=staged_terrains,
        staged_icons=staged_icons,
        staged_bytes=staged_bytes,
        msbt_warnings=prep.msbt_warnings,
        warning_details_out=val_warning_details,
        vanilla_bins=staged_vanilla_bins,
        choices=choices,
        abandoned_ids=abandoned_ids,
        unserializable_bins=unserializable_bins,
    )

    # 6. Build in sibling temp dir, readback-verify EVERY choice, then deliver atomically
    tmp_parent = raw_dir.parent
    tmp_parent.mkdir(parents=True, exist_ok=True)
    tmp_stage = Path(tempfile.mkdtemp(dir=tmp_parent, prefix=".fefw-merge-"))
    stage_romfs = tmp_stage / "romfs"
    created_raw_dir = False

    try:
        stage_romfs.mkdir(parents=True, exist_ok=True)
        written_rels: list[str] = []

        for rel_posix in sorted(staged_bytes):
            _check_cancelled()
            blob = staged_bytes[rel_posix]
            dest = stage_romfs / rel_posix
            try:
                msb.ensure_not_vanilla_file(
                    dest,
                    "Mod 合并导出",
                    van_inodes,
                    plan.vanilla_root,
                    plan.vanilla_gamedata,
                    eff_romfs,
                    protect_romfs=True,
                )
            except ValueError as exc:
                raise MergePathError(str(exc)) from exc
            _write_staged_blob(dest, blob)
            written_rels.append(rel_posix)

        # Verify no double romfs/romfs nesting
        if any(_normalize_output_path_segment_key(p.name) == "romfs" for p in stage_romfs.iterdir()):
            raise MergePathError("检测到非法双层 romfs/romfs 目录结构，已中止导出。")

        # Readback verification from staged disk files before delivery
        _check_cancelled()
        readback_bins: dict[str, gb.BinFile] = {}
        for rel_posix in written_rels:
            staged_p = stage_romfs / rel_posix
            disk_bytes = staged_p.read_bytes()
            if disk_bytes != staged_bytes[rel_posix]:
                raise MergeValidationError(f"回读核对失败：暂存文件 {rel_posix} 内容与预期不一致")
            if rel_posix in staged_bins:
                gv.verify_raw_bin_bytes(disk_bytes)
                readback_bins[rel_posix] = gb.read_bin(disk_bytes)

        # Independent BIN manifest readback verification (covers written AND omitted reverted_paths!)
        for rel_posix, (b_manifest, vp) in sorted(staged_bin_manifests.items()):
            staged_p = stage_romfs / rel_posix
            try:
                rb_bf = mmbs.verify_bin_readback(rel_posix, staged_p, b_manifest, van_path=vp)
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc
            if rb_bf is not None:
                readback_bins[rel_posix] = rb_bf
                if rel_posix in staged_dispos_absent:
                    try:
                        mmd.verify_dispos_file_absent_rows(rel_posix, rb_bf, staged_dispos_absent[rel_posix])
                    except Exception as exc:
                        raise MergeValidationError(str(exc)) from exc

        # Independent readback for no-baseline copied Dispos files
        for rel_posix, src_bytes in sorted(staged_new_dispos_bytes.items()):
            staged_p = stage_romfs / rel_posix
            if not staged_p.is_file() or staged_p.is_symlink():
                raise MergeValidationError(f"新增 Dispos 回读核对失败：暂存文件缺失 ({rel_posix})")
            disk_b = staged_p.read_bytes()
            if disk_b != src_bytes:
                raise MergeValidationError(f"新增 Dispos 回读核对失败：暂存文件与源文件不一致 ({rel_posix})")
            try:
                gv.verify_raw_bin_bytes(disk_b)
                nd_bf = gb.read_bin(disk_b)
            except Exception as exc:
                raise MergeValidationError(f"新增 Dispos 回读解析失败 ({rel_posix})：{exc}") from exc
            nd_tbl, nd_blks = mmd.validate_dispos_bin_structure(nd_bf, "新增文件", rel_posix)
            if nd_tbl is None or nd_blks:
                raise MergeValidationError(
                    f"新增 Dispos 回读结构核对失败 ({rel_posix})：{nd_blks[:2]}"
                )
            if not mmd.dispos_indices_valid(nd_bf):
                raise MergeValidationError(f"新增 Dispos 回读索引核对失败 ({rel_posix})：idx 不连续或重复")
            readback_bins[rel_posix] = nd_bf

        # Independent 3-way Dispos disk readback verification from immutable raw bytes
        # (never trusts builder output `bin_file`/`blob` and cannot alias mutated builder inputs!)
        for rel_posix, (d_van_bytes, d_a_bytes, d_b_bytes, d_a_pres, d_b_pres) in sorted(staged_dispos_three_way.items()):
            staged_p = stage_romfs / rel_posix
            try:
                rb_ind = mmd.verify_dispos_against_three_way_inputs(
                    rel_posix,
                    staged_p,
                    gb.read_bin(d_van_bytes),
                    gb.read_bin(d_a_bytes),
                    gb.read_bin(d_b_bytes),
                    choices,
                    a_file_present=d_a_pres,
                    b_file_present=d_b_pres,
                )
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc
            if rb_ind is not None:
                readback_bins[rel_posix] = rb_ind

        for rel_posix, (build_res, vp) in sorted(staged_msbt.items()):
            staged_p = stage_romfs / rel_posix
            try:
                mmm.verify_msbt_readback(rel_posix, staged_p, build_res, van_path=vp)
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc

        for rel_posix, (t_res, vp) in sorted(staged_terrains.items()):
            staged_p = stage_romfs / rel_posix
            try:
                mmt.verify_terrain_readback(rel_posix, staged_p, t_res, van_path=vp)
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc

        for rel_posix, (f_res, vp) in sorted(staged_faces.items()):
            staged_p = stage_romfs / rel_posix
            try:
                mmf.verify_face_arc_readback(rel_posix, staged_p, f_res, van_path=vp)
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc

        for rel_posix, (i_res, vp) in sorted(staged_icons.items()):
            staged_p = stage_romfs / rel_posix
            try:
                mmi.verify_icon_arc_readback(rel_posix, staged_p, i_res, van_path=vp)
            except Exception as exc:
                raise MergeValidationError(str(exc)) from exc

        # Independent structural-choice readback verification directly against analysis-time frozen 3-way snapshots (P2-02)
        def _load_van_bin_for_readback(rel_p: str) -> gb.BinFile | None:
            vp = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_p, van_index=van_index)
            if vp is None or not vp.is_file():
                return None
            return gb.read_bin(vp)

        try:
            mmbs.verify_struct_choices_readback(
                plan.conflicts,
                choices,
                readback_bins,
                _load_van_bin_for_readback,
                allowed_person_slot_remaps=actual_person_slot_remaps,
            )
            mmd.verify_dispos_choices_readback(
                plan.conflicts,
                choices,
                readback_bins,
                _load_van_bin_for_readback,
            )
        except Exception as exc:
            raise MergeValidationError(str(exc)) from exc

        for cid, citem in plan.conflicts.items():
            if (
                citem.table in ("MSBT", "地形", "头像", "图标", RESOURCE_TABLE_NAME)
                or citem.struct_meta is not None
                or citem.dispos_meta is not None
                or citem.resource_meta is not None
            ):
                continue
            ch = choices[cid]
            expected_val = (
                citem.a_val if ch == CHOICE_A else (citem.b_val if ch == CHOICE_B else citem.base_val)
            )
            if citem.rel_path in readback_bins:
                rb_bf = readback_bins[citem.rel_path]
            else:
                vp = mm_inputs.find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, citem.rel_path, van_index=van_index)
                if vp is None:
                    raise MergeValidationError(f"回读核对失败：找不到 {citem.rel_path} 用于核对冲突选择")
                rb_bf = gb.read_bin(vp)
            found, actual_val = _lookup_value_by_row_id(
                rb_bf,
                citem.table,
                citem.group,
                citem.row_id,
                citem.field,
            )
            if not found or not mmbs.values_equal_exact(actual_val, expected_val):
                raise MergeValidationError(
                    f"回读核对失败：{citem.rel_path} [{citem.row_display}.{citem.field_display}] "
                    f"预期={expected_val!r}，实际={actual_val!r}"
                )

        # Independent plain RomFS resource disk readback verification against frozen analysis digests
        verify_resource_choices_readback(plan, choices, stage_romfs, written_rels)

        # Verify physical staged files match expected written_rels 1-to-1 with distinct inodes right before delivery
        _verify_staged_physical_manifest(stage_romfs, written_rels)

        # Re-validate target directory right before final delivery (guards against concurrent additions/replacements)
        _check_cancelled()
        if raw_dir_existed:
            if not raw_dir.exists() or raw_dir.is_symlink() or not raw_dir.is_dir():
                raise MergePathError(f"交付前检测到导出目标目录已被移除或替换：{raw_dir}")
            if msb.dir_fs_id(raw_dir) != orig_raw_fs_id:
                raise MergePathError(f"交付前检测到导出目标目录身份发生变化，已中止交付并保留原内容：{raw_dir}")
        else:
            if raw_dir.exists() or raw_dir.is_symlink():
                raise MergePathError(f"交付前检测到导出目标路径已被外部创建，已中止交付并保留原内容：{raw_dir}")

        validate_merge_export_target(plan, raw_dir, romfs_root=eff_romfs)

        # Atomic empty-dir-only delivery
        if not raw_dir.exists():
            raw_dir.mkdir(parents=True, exist_ok=True)
            created_raw_dir = True

        if deliver_into_selected:
            _deliver_into_empty_dir(raw_dir, stage_romfs)
        else:
            if out_romfs.exists() or out_romfs.is_symlink():
                raise MergePathError(f"导出目标路径已存在：{out_romfs}")
            os.rename(stage_romfs, out_romfs)

        fmt_parts = ["二进制"]
        if staged_msbt:
            fmt_parts.append("MSBT")
        if staged_terrains:
            fmt_parts.append("地形")
        if staged_faces:
            fmt_parts.append("头像")
        if staged_icons:
            fmt_parts.append("图标")
        if prep.staged_resources:
            fmt_parts.append("普通资源")
        fmt_label = "/".join(fmt_parts) + "格式"

        return {
            "target": out_romfs,
            "files": [str(out_romfs / rel) for rel in written_rels],
            "rel_paths": written_rels,
            "written_count": len(written_rels),
            "reverted_paths": sorted(reverted_paths),
            "resolved_conflicts": len(plan.conflicts),
            "auto_merged": prep.auto_merged,
            "person_slot_remaps": actual_person_slot_remaps,
            "validation_summary": (
                f"{fmt_label}、引用完整性及 {len(plan.conflicts)} 项冲突回读核对全部通过"
            ),
            "warnings": val_warnings,
            "warning_details": val_warning_details,
        }
    except BaseException:
        if created_raw_dir and not raw_dir_existed:
            shutil.rmtree(raw_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)
