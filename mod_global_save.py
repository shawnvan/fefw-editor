"""mod_global_save.py - Headless (no-Tk) global Save All and Unified RomFS Export workflow.

Coordinates all loaded Mod Workbench editor sessions (Item/Skill shared session,
Job session, Person session, and Map session) in a single four-stage pipeline:
1. Collect applied modifications from loaded sessions (deduplicating shared Item/Skill).
2. Deduplicate / 3-way merge overlapping paths (Person.bin across Person & Map)
   and validate the layered final state (merged > current Mod > vanilla).
3. Commit atomically (in-place via commit_staged_files_with_backup, or unified
   RomFS via sibling staging directory with single-pass base Mod copy).
4. Sync in-memory session baselines only after an in-place save succeeds.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import mod_tool as mt
import msbt
import person_config as pc
import skill_config as skc

SOURCE_ITEM_SKILL = "道具与特技"
SOURCE_JOB = "兵种与转职"
SOURCE_PERSON = "角色与立绘"
SOURCE_MAP = "地图与关卡"

_BACKUP_SUFFIX_RE = re.compile(r"\.bak\d*$", re.IGNORECASE)
_SKILL_SENTINELS = frozenset({"", "SID_無し"})
_JOB_SENTINELS = frozenset({"", "JID_無し"})
_ITEM_SENTINELS = frozenset({"", "IID_無し"})
_RIDE_SENTINELS = frozenset({"", "RID_無し"})
_LEGION_SENTINELS = frozenset({"", "LID_無し"})
_SCALAR_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "s8": (-128, 127),
    "u8": (0, 255),
    "b8": (0, 255),
    "s16": (-32768, 32767),
    "u16": (0, 65535),
    "b16": (0, 65535),
    "s32": (-(1 << 31), (1 << 31) - 1),
    "u32": (0, (1 << 32) - 1),
    "b32": (0, (1 << 32) - 1),
    "s64": (-(1 << 63), (1 << 63) - 1),
    "u64": (0, (1 << 64) - 1),
    "b64": (0, (1 << 64) - 1),
}


class GlobalSaveError(ValueError):
    """Base error for global save / unified RomFS export."""


class GlobalPathError(GlobalSaveError):
    """Target path protection, emptiness, G0 restriction, or source-Mod overlap error."""


class GlobalMergeConflictError(GlobalSaveError):
    """Unmergeable duplicate path or 3-way merge conflict."""


class GlobalValidationError(GlobalSaveError):
    """Cross-session reference, deleted-skill, or format validation error."""


@dataclass
class GlobalSessionBundle:
    """Loaded editor sessions and roots passed from the UI or headless caller."""

    vanilla_root: Path
    mod_data_root: Path | None = None
    romfs_root: Path | None = None
    item_skill_session: ic.ItemConfigSession | None = None
    job_session: jc.JobConfigSession | None = None
    person_session: pc.PersonConfigSession | None = None
    map_session: mc.MapConfigSession | None = None


@dataclass
class StagedEntry:
    """Single pending output file emitted by an editor session or merge step."""

    rel_path: str
    source: str
    kind: str  # "bin" | "msbt" | "terrain" | "asset"
    data: bytes
    equals_vanilla: bool
    bin_file: gb.BinFile | None = None
    base_bin: gb.BinFile | None = None
    van_bin: gb.BinFile | None = None
    sources: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.sources:
            self.sources = (self.source,)


@dataclass
class GlobalChangeSummary:
    """Summary used by the shared confirmation dialog and preview callers."""

    has_changes: bool
    modules: list[tuple[str, list[str]]]
    rel_paths: list[str]
    file_count: int
    reverted_paths: list[str]
    has_person_both_sides: bool
    base_mod_copy_count: int = 0


# ---------------------------------------------------------------------------
# Path, G0, and exclusion guards
# ---------------------------------------------------------------------------

def _resolve_vanilla_roots(bundle: GlobalSessionBundle) -> tuple[Path, Path]:
    van_gd = mp._find_vanilla_gamedata(Path(bundle.vanilla_root))
    van_base = van_gd.parent if van_gd.name == "GameData" else Path(bundle.vanilla_root)
    return van_base, van_gd


def _effective_mod_data_root(bundle: GlobalSessionBundle) -> Path | None:
    if bundle.mod_data_root is not None:
        return mp.resolve_mod_data_root(Path(bundle.mod_data_root))
    for sess in (
        bundle.item_skill_session,
        bundle.job_session,
        bundle.person_session,
    ):
        if sess is not None and getattr(sess, "mod_data_root", None) is not None:
            return mp.resolve_mod_data_root(Path(sess.mod_data_root))
    if bundle.map_session is not None and bundle.map_session.mod_romfs is not None:
        return mp.resolve_mod_data_root(Path(bundle.map_session.mod_romfs))
    return None


def _effective_romfs_root(bundle: GlobalSessionBundle) -> Path | None:
    if bundle.romfs_root is not None:
        return Path(bundle.romfs_root)
    if bundle.person_session is not None and bundle.person_session.romfs_root is not None:
        return Path(bundle.person_session.romfs_root)
    if bundle.job_session is not None and getattr(bundle.job_session, "_romfs_root", None) is not None:
        return Path(bundle.job_session._romfs_root)
    return None


def detect_g0_unsupported(
    bundle: GlobalSessionBundle,
    *,
    extra_paths: tuple[Path | None, ...] = (),
) -> tuple[bool, str]:
    """Return `(is_g0, reason)` when loaded Mod, sessions, or target paths belong to a G0 Mod."""
    probes: list[Path | None] = []
    mod_root = _effective_mod_data_root(bundle)
    if mod_root is not None:
        probes.extend([mod_root, mod_root / "GameData"])
        if mod_root.name.lower() == "g0-data":
            probes.append(mod_root.parent)
    probes.extend(extra_paths)

    state, _pack_root, detail = msb.classify_g0_dir(*probes)
    if state != "none":
        msg = "当前加载或指向 G0 增量 Mod，首版「保存全部」与「统一导出 RomFS」暂不支持 G0 写回/导出，请使用各编辑器原有入口。"
        if detail:
            msg = f"{msg}（{detail}）"
        return True, msg

    for sess in (bundle.item_skill_session, bundle.job_session, bundle.person_session):
        if sess is not None and callable(getattr(sess, "is_g0_mod", None)) and sess.is_g0_mod():
            return (
                True,
                "当前加载的是 G0 增量 Mod，首版「保存全部」与「统一导出 RomFS」暂不支持 G0 写回/导出，请使用各编辑器原有入口。",
            )
    return False, ""


def is_excluded_base_mod_file(rel: Path) -> bool:
    """Return True if a file under source Mod should be excluded from unified RomFS export."""
    parts = rel.parts
    if not parts:
        return True
    for part in parts:
        if mp.is_macos_metadata(part):
            return True
        if part.startswith(".fefw-export-") or part.startswith(".fefw-"):
            return True
    name = parts[-1]
    lower = name.lower()
    if _BACKUP_SUFFIX_RE.search(name):
        return True
    if lower.endswith((".tmp", ".swp", ".lock", ".plan")) or name.endswith("~"):
        return True
    if ".tmp-" in lower or name in (".project.lock", ".mod_export.lock", "resources.bin", "resource-manifest.json"):
        return True
    return False


def resolve_export_romfs_target(selected_dir: Path) -> tuple[Path, Path, bool]:
    """Resolve user-selected empty directory to `(raw_dir, out_romfs_dir, deliver_into_selected_dir)`.

    Guarantees a single `romfs/` layer with no `romfs/romfs/` nesting even if the
    selected empty directory itself is named `romfs`.
    """
    raw_dir = Path(selected_dir)
    if raw_dir.name.lower() == "romfs":
        return raw_dir, raw_dir, True
    return raw_dir, raw_dir / "romfs", False


def _collect_protected_inodes(
    bundle: GlobalSessionBundle,
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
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
    extra_files: list[Path | None] = []
    iss = bundle.item_skill_session
    if iss is not None:
        roots.extend(iss._vanilla_baseline_dirs())
        extra_files.extend(
            [
                iss.van_item_path,
                iss.van_legion_path,
                iss.van_skill_path,
                iss.van_item_msg_path,
                iss.van_skill_msg_path,
            ]
        )
    return msb.collect_file_inodes(roots, extra_files=tuple(extra_files))


def _ensure_not_protected_dir_global(
    target_dir: Path,
    label: str,
    bundle: GlobalSessionBundle,
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
) -> None:
    try:
        msb.ensure_not_protected_dir(
            target_dir,
            label,
            van_base,
            van_gd,
            romfs_root,
            protect_romfs=True,
            forbid_ancestor=True,
        )
    except ValueError as exc:
        raise GlobalPathError(str(exc)) from exc

    # Also check vanilla baseline dirs such as CNzh/JPja/Msg/etc.
    iss = bundle.item_skill_session
    if iss is not None:
        for bdir in iss._vanilla_baseline_dirs():
            if msb.is_same_or_within_fs(target_dir, bdir) or msb.is_same_or_within_fs(bdir, target_dir):
                raise GlobalPathError(f"{label}不能指向或覆盖原版基线目录：{target_dir}")


def _ensure_not_vanilla_file_global(
    dest: Path,
    label: str,
    van_inodes: set[tuple[int, int]],
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
) -> None:
    try:
        msb.ensure_not_vanilla_file(
            dest,
            label,
            van_inodes,
            van_base,
            van_gd,
            romfs_root,
            protect_romfs=True,
        )
    except ValueError as exc:
        raise GlobalPathError(str(exc)) from exc


def _validate_save_target(
    bundle: GlobalSessionBundle,
    target_data_root: Path | None,
) -> tuple[Path, Path, Path, Path | None]:
    is_g0, g0_reason = detect_g0_unsupported(bundle, extra_paths=(target_data_root,))
    if is_g0:
        raise GlobalPathError(g0_reason)

    raw_target = target_data_root if target_data_root is not None else _effective_mod_data_root(bundle)
    if raw_target is None:
        raise GlobalPathError("当前未加载可写的普通 Mod 目录，无法执行「保存全部」；请改用「统一导出 RomFS」。")
    data_root = mp.resolve_mod_data_root(Path(raw_target))
    is_g0_resolved, g0_reason_res = detect_g0_unsupported(
        bundle,
        extra_paths=(data_root, data_root / "GameData"),
    )
    if is_g0_resolved:
        raise GlobalPathError(g0_reason_res)

    van_base, van_gd = _resolve_vanilla_roots(bundle)
    romfs_root = _effective_romfs_root(bundle)
    _ensure_not_protected_dir_global(data_root, "保存全部", bundle, van_base, van_gd, romfs_root)
    return data_root, van_base, van_gd, romfs_root


def validate_export_target_dir(
    bundle: GlobalSessionBundle,
    selected_dir: Path,
) -> tuple[Path, Path, bool]:
    """Validate unified RomFS export target before staging or showing confirmation."""
    is_g0, g0_reason = detect_g0_unsupported(bundle)
    if is_g0:
        raise GlobalPathError(g0_reason)

    raw_dir, out_romfs, deliver_into_selected = resolve_export_romfs_target(selected_dir)

    t_state, _t_pack, t_reason = msb.classify_g0_dir(raw_dir, out_romfs)
    if t_state != "none":
        raise GlobalPathError(
            f"导出目录包含 G0 Mod 结构，禁止按普通 RomFS 覆盖：{raw_dir}"
            + (f"（{t_reason}）" if t_reason else "")
        )

    van_base, van_gd = _resolve_vanilla_roots(bundle)
    romfs_root = _effective_romfs_root(bundle)
    _ensure_not_protected_dir_global(raw_dir, "统一导出 RomFS", bundle, van_base, van_gd, romfs_root)
    _ensure_not_protected_dir_global(out_romfs, "统一导出 RomFS", bundle, van_base, van_gd, romfs_root)

    src_mod = _effective_mod_data_root(bundle)
    if src_mod is not None:
        forbidden_srcs = [src_mod]
        if src_mod.name.lower() == "romfs":
            forbidden_srcs.append(src_mod.parent)
        for src_root in forbidden_srcs:
            if (
                msb.is_same_or_within_fs(raw_dir, src_root)
                or msb.is_same_or_within_fs(src_root, raw_dir)
                or msb.is_same_or_within_fs(out_romfs, src_root)
                or msb.is_same_or_within_fs(src_root, out_romfs)
            ):
                raise GlobalPathError(f"导出目录不能与当前源 Mod 目录重叠：{raw_dir} <-> {src_root}")

    if raw_dir.exists():
        if not raw_dir.is_dir():
            raise GlobalPathError(f"导出目标路径不是目录：{raw_dir}")
        non_meta = [p for p in raw_dir.iterdir() if not mp.is_macos_metadata(p.name)]
        if non_meta:
            raise GlobalPathError(f"导出目标目录必须为空目录（当前已有 {len(non_meta)} 项内容）：{raw_dir}")

    return raw_dir, out_romfs, deliver_into_selected


# ---------------------------------------------------------------------------
# Stage 1: Collect modified entries from loaded sessions
# ---------------------------------------------------------------------------

def _bin_equals(a: gb.BinFile | None, b: gb.BinFile | None) -> bool:
    if a is None or b is None:
        return a is b
    return not bool(gb.diff_bins(a, b).get("tables"))


def _describe_bin_range_violation(bf: gb.BinFile, rel_path: str) -> str | None:
    """Locate the first scalar/array field whose integer value violates its binary storage range."""
    for tbl in bf.tables:
        int_fields = [f for f in tbl.fields if f.ftype in _SCALAR_INT_BOUNDS]
        if not int_fields:
            continue
        row_iter: list[tuple[str, int, gb.Row]] = []
        if tbl.kind == 2:
            for grp in tbl.groups:
                for idx, row in enumerate(grp.rows):
                    row_iter.append((grp.name, idx, row))
        else:
            for idx, row in enumerate(tbl.rows):
                row_iter.append(("", idx, row))
        for gname, idx, row in row_iter:
            rlabel = row.key or f"#{idx}"
            loc = f"{tbl.name}/{gname}/{rlabel}" if gname else f"{tbl.name}/{rlabel}"
            for fdef in int_fields:
                lo, hi = _SCALAR_INT_BOUNDS[fdef.ftype]
                val = row.values.get(fdef.unique_name)
                if isinstance(val, bool) or not isinstance(val, int) or val < lo or val > hi:
                    return (
                        f"{rel_path} [{loc}] 字段「{fdef.unique_name}」({fdef.ftype}) "
                        f"数值 {val!r} 超出存储范围 [{lo}, {hi}]"
                    )
    return None


def _serialize_bin_checked(bf: gb.BinFile, rel_path: str) -> bytes:
    """Serialize a BinFile and enrich struct/type errors with file, record, and field context."""
    try:
        return gb.write_bin(bf)
    except Exception as exc:
        detail = _describe_bin_range_violation(bf, rel_path)
        if detail:
            raise GlobalValidationError(f"序列化失败：{detail}（原始错误：{exc}）") from exc
        raise GlobalValidationError(f"序列化 {rel_path} 失败：{exc}") from exc


def _resolve_dest_in_data_root(data_root: Path, rel_path: str) -> Path:
    rel = Path(rel_path)
    parts = rel.parts
    if parts and parts[0].lower() == "gamedata":
        gd_dir = mp._find_child_dir_ci(data_root, "GameData") or (data_root / "GameData")
        return gd_dir.joinpath(*parts[1:])
    if parts and parts[0].lower() == "msg":
        msg_dir = mp._find_child_dir_ci(data_root, "Msg") or (data_root / "Msg")
        return msg_dir.joinpath(*parts[1:])
    return data_root / rel


def _collect_item_skill_entries(
    iss: ic.ItemConfigSession,
    *,
    mode: str,
    target_data_root: Path | None,
) -> tuple[list[StagedEntry], list[str]]:
    entries: list[StagedEntry] = []
    summary_items: list[str] = []
    same_mod_root = bool(
        mode in ("save", "export")
        and target_data_root is not None
        and iss.mod_data_root is not None
        and mp.resolve_mod_data_root(iss.mod_data_root).resolve() == target_data_root.resolve()
    )
    target_gd = (
        (mp._find_child_dir_ci(target_data_root, "GameData") or (target_data_root / "GameData"))
        if target_data_root is not None
        else None
    )

    bin_specs = (
        (iss._item_dirty, "Item.bin", iss.van_bf, iss.base_bf, iss.cur_bf),
        (iss._legion_dirty, "Legion.bin", iss.van_legion_bf, iss.base_legion_bf, iss.cur_legion_bf),
        (iss._skill_dirty, "Skill.bin", iss.van_skill_bf, iss.base_skill_bf, iss.cur_skill_bf),
    )
    for is_dirty, fname, van_bf, base_bf, cur_bf in bin_specs:
        if not is_dirty or cur_bf is None:
            continue
        out_bf = cur_bf
        if same_mod_root and target_gd is not None:
            dest_p = target_gd / fname
            if dest_p.is_file():
                cur_disk_sha = msb.file_sha256_hex(dest_p)
                if cur_disk_sha != iss._base_disk_sha.get(fname):
                    disk_bf = gb.read_bin(dest_p)
                    m_base = base_bf or cur_bf
                    merged_bytes, m_info = ma.merge_bin_three_way(m_base, disk_bf, cur_bf)
                    if m_info.get("conflicts"):
                        raise GlobalMergeConflictError(
                            f"GameData/{fname} 已被外部修改且存在冲突，请先重新解析后再保存：{m_info['conflicts'][:3]}"
                        )
                    out_bf = gb.read_bin(merged_bytes)
        blob = _serialize_bin_checked(out_bf, f"GameData/{fname}")
        eq_van = _bin_equals(van_bf, out_bf) if van_bf is not None else False
        entries.append(
            StagedEntry(
                rel_path=f"GameData/{fname}",
                source=SOURCE_ITEM_SKILL,
                kind="bin",
                data=blob,
                equals_vanilla=eq_van,
                bin_file=out_bf,
                base_bin=base_bf,
                van_bin=van_bf,
            )
        )
        summary_items.append(fname)

    if iss._msg_dirty and iss.item_msg_doc is not None:
        blob = msb.compress_msbt_doc(iss.item_msg_doc, level=19)
        entries.append(
            StagedEntry(
                rel_path="Msg/CNzh/Item.msbt.zst",
                source=SOURCE_ITEM_SKILL,
                kind="msbt",
                data=blob,
                equals_vanilla=not iss._msg_has_changes_vs_vanilla(),
            )
        )
        summary_items.append("Item.msbt.zst")

    if iss._skill_msg_dirty and iss.skill_msg_doc is not None:
        blob = msb.compress_msbt_doc(iss.skill_msg_doc, level=19)
        entries.append(
            StagedEntry(
                rel_path="Msg/CNzh/Skill.msbt.zst",
                source=SOURCE_ITEM_SKILL,
                kind="msbt",
                data=blob,
                equals_vanilla=not iss._skill_msg_has_changes_vs_vanilla(),
            )
        )
        summary_items.append("Skill.msbt.zst")

    return entries, summary_items


def _collect_job_entries(js: jc.JobConfigSession) -> tuple[list[StagedEntry], list[str]]:
    entries: list[StagedEntry] = []
    summary_items: list[str] = []
    if js.dirty_bin:
        blob = _serialize_bin_checked(js.cur_job, "GameData/Job.bin")
        entries.append(
            StagedEntry(
                rel_path="GameData/Job.bin",
                source=SOURCE_JOB,
                kind="bin",
                data=blob,
                equals_vanilla=_bin_equals(js.van_job, js.cur_job),
                bin_file=js.cur_job,
                base_bin=js.base_job,
                van_bin=js.van_job,
            )
        )
        summary_items.append("Job.bin")
    if js.dirty_msg and js.cur_msg_doc is not None:
        blob = msb.compress_msbt_doc(js.cur_msg_doc, level=19)
        eq_van = jc._msg_states_equal(js._cur_msg_state(), js._van_msg_state)
        entries.append(
            StagedEntry(
                rel_path="Msg/CNzh/Job.msbt.zst",
                source=SOURCE_JOB,
                kind="msbt",
                data=blob,
                equals_vanilla=eq_van,
            )
        )
        summary_items.append("Job.msbt.zst")
    return entries, summary_items


def _active_forked_fids(ps: pc.PersonConfigSession) -> dict[str, str]:
    active_fids = {r.key for r in ps.asset_appearance_table().rows if r.key}
    return {
        nf: sf
        for nf, sf in ps.forked_fid_sources.items()
        if nf in active_fids and sf and sf != nf
    }


def _collect_person_entries(
    ps: pc.PersonConfigSession,
    *,
    mode: str,
    target_data_root: Path | None,
) -> tuple[list[StagedEntry], list[str], list[str]]:
    entries: list[StagedEntry] = []
    summary_items: list[str] = []
    warnings: list[str] = []

    for slot, fname in ps._bin_specs.items():
        if not ps.dirty_bins.get(slot):
            continue
        cur_bf = ps.cur_bins[slot]
        base_bf = ps.base_bins[slot]
        van_bf = ps.van_bins[slot]
        blob = _serialize_bin_checked(cur_bf, f"GameData/{fname}")
        entries.append(
            StagedEntry(
                rel_path=f"GameData/{fname}",
                source=SOURCE_PERSON,
                kind="bin",
                data=blob,
                equals_vanilla=_bin_equals(van_bf, cur_bf),
                bin_file=cur_bf,
                base_bin=base_bf,
                van_bin=van_bf,
            )
        )
        summary_items.append(fname)

    for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
        if not ps.dirty_msgs.get(mkey) or ps.msg_docs.get(mkey) is None:
            continue
        doc = ps.msg_docs[mkey]
        assert doc is not None
        cur_t, cur_a, cur_s = msbt.read_doc_arg_data(doc, replace_tilde=True)
        eq_van = msb.arg_msg_states_equal(
            cur_t,
            cur_a,
            cur_s,
            ps._van_msgs[mkey],
            ps._van_arg_labels[mkey],
            ps._van_arg_segments[mkey],
        )
        blob = msb.compress_msbt_doc(doc, level=19)
        entries.append(
            StagedEntry(
                rel_path=f"Msg/CNzh/{fname}",
                source=SOURCE_PERSON,
                kind="msbt",
                data=blob,
                equals_vanilla=eq_van,
            )
        )
        summary_items.append(fname)

    if ps.staged_portraits:
        for _dest, blob, rel_posix in msb.stage_spine_portraits(ps.staged_portraits, Path(".")):
            entries.append(
                StagedEntry(
                    rel_path=rel_posix,
                    source=SOURCE_PERSON,
                    kind="asset",
                    data=blob,
                    equals_vanilla=False,
                )
            )
        summary_items.append(f"Spine立绘({len(ps.staged_portraits)})")

    if mode == "save" and target_data_root is not None and _active_forked_fids(ps):
        face_writes, face_cnt, face_warnings = ps._build_forked_face_arc_writes(target_data_root)
        warnings.extend(face_warnings)
        for dest, blob in face_writes:
            rel_posix = dest.relative_to(target_data_root).as_posix()
            entries.append(
                StagedEntry(
                    rel_path=rel_posix,
                    source=SOURCE_PERSON,
                    kind="asset",
                    data=blob,
                    equals_vanilla=False,
                )
            )
        if face_cnt:
            summary_items.append(f"头像贴图包({face_cnt})")

    return entries, summary_items, warnings


def _collect_map_entries(ms: mc.MapConfigSession) -> tuple[list[StagedEntry], list[str]]:
    ms.reconcile_dirty_flags()
    nb, nt = ms.dirty_summary()
    if not nb and not nt:
        return [], []
    entries: list[StagedEntry] = []
    summary_items: list[str] = []

    for rel in sorted(ms._dirty_bins):
        cur_bf = ms._cur_bins.get(rel)
        if cur_bf is None:
            continue
        base_bf = ms._base_bins.get(rel)
        van_bf = ms._van_bins.get(rel)
        blob = _serialize_bin_checked(cur_bf, f"GameData/{rel}")
        eq_van = _bin_equals(van_bf, cur_bf) if van_bf is not None else False
        entries.append(
            StagedEntry(
                rel_path=f"GameData/{rel}",
                source=SOURCE_MAP,
                kind="bin",
                data=blob,
                equals_vanilla=eq_van,
                bin_file=cur_bf,
                base_bin=base_bf,
                van_bin=van_bf,
            )
        )
        summary_items.append(rel)

    for fname in sorted(ms._dirty_terrains):
        cur_obj = ms._cur_terrains.get(fname)
        if cur_obj is None:
            continue
        van_obj = ms._van_terrains.get(fname)
        blob = json.dumps(cur_obj, ensure_ascii=False, indent=4).encode("utf-8")
        entries.append(
            StagedEntry(
                rel_path=f"GameData/Terrains/{fname}",
                source=SOURCE_MAP,
                kind="terrain",
                data=blob,
                equals_vanilla=(cur_obj == van_obj),
            )
        )
        summary_items.append(f"Terrains/{fname}")

    return entries, summary_items


def collect_staged_entries(
    bundle: GlobalSessionBundle,
    *,
    mode: str = "preview",
    target_data_root: Path | None = None,
) -> tuple[list[StagedEntry], list[tuple[str, list[str]]], list[str]]:
    """Collect applied changes from all loaded sessions (shared Item/Skill processed once)."""
    entries: list[StagedEntry] = []
    modules: list[tuple[str, list[str]]] = []
    warnings: list[str] = []
    seen_session_ids: set[int] = set()

    if bundle.item_skill_session is not None and id(bundle.item_skill_session) not in seen_session_ids:
        seen_session_ids.add(id(bundle.item_skill_session))
        if bundle.item_skill_session.has_unsaved_changes():
            iss_entries, iss_items = _collect_item_skill_entries(
                bundle.item_skill_session,
                mode=mode,
                target_data_root=target_data_root,
            )
            if iss_entries:
                entries.extend(iss_entries)
                modules.append((SOURCE_ITEM_SKILL, iss_items))

    if bundle.job_session is not None and id(bundle.job_session) not in seen_session_ids:
        seen_session_ids.add(id(bundle.job_session))
        if bundle.job_session.has_unsaved_changes():
            job_entries, job_items = _collect_job_entries(bundle.job_session)
            if job_entries:
                entries.extend(job_entries)
                modules.append((SOURCE_JOB, job_items))

    if bundle.person_session is not None and id(bundle.person_session) not in seen_session_ids:
        seen_session_ids.add(id(bundle.person_session))
        if bundle.person_session.has_unsaved_changes():
            p_entries, p_items, p_warnings = _collect_person_entries(
                bundle.person_session,
                mode=mode,
                target_data_root=target_data_root,
            )
            warnings.extend(p_warnings)
            if p_entries:
                entries.extend(p_entries)
                modules.append((SOURCE_PERSON, p_items))

    if bundle.map_session is not None and id(bundle.map_session) not in seen_session_ids:
        seen_session_ids.add(id(bundle.map_session))
        m_entries, m_items = _collect_map_entries(bundle.map_session)
        if m_entries:
            entries.extend(m_entries)
            modules.append((SOURCE_MAP, m_items))

    return entries, modules, warnings


# ---------------------------------------------------------------------------
# Stage 2: Merge, conflict detection, layered resolution & validation
# ---------------------------------------------------------------------------

def _lookup_row_field_value(
    bf: gb.BinFile | None,
    table_name: str,
    group_name: str,
    row_key: str,
    field_name: str,
) -> Any:
    if bf is None or not field_name:
        return None
    tbl = bf.table(table_name)
    if tbl is None:
        return None
    rows: list[gb.Row]
    if tbl.kind == 2 and group_name:
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        rows = grp.rows if grp is not None else []
    else:
        rows = tbl.rows
    row = next((r for r in rows if r.key == row_key), None)
    if row is None:
        return None
    return row.values.get(field_name)


def _format_person_merge_conflicts(
    conflicts: list[dict[str, Any]],
    *,
    inc_source: str,
    ours_source: str,
    inc_bf: gb.BinFile | None,
    ours_bf: gb.BinFile | None,
    person_session: pc.PersonConfigSession | None,
) -> str:
    lines: list[str] = []
    for c in conflicts[:10]:
        tname = str(c.get("table", "個人"))
        gname = str(c.get("group", ""))
        row_id = str(c.get("row", ""))
        field_name = str(c.get("field", ""))
        reason = str(c.get("reason", "conflict"))

        person_label = row_id or "(未知条目)"
        if row_id and person_session is not None and row_id.startswith("PID_"):
            try:
                zh = person_session.person_name(row_id)
                if zh and zh != row_id.removeprefix("PID_"):
                    person_label = f"{row_id}（{zh}）"
            except Exception:
                pass

        if field_name:
            v_inc = _lookup_row_field_value(inc_bf, tname, gname, row_id, field_name)
            v_ours = _lookup_row_field_value(ours_bf, tname, gname, row_id, field_name)
            lines.append(
                f"• 角色 {person_label} · 字段「{field_name}」冲突："
                f"{inc_source}={v_inc!r} vs {ours_source}={v_ours!r}（来源：{inc_source} / {ours_source}）"
            )
        else:
            lines.append(
                f"• 角色/记录 {person_label}（表 {tname}）冲突：{reason}（来源：{inc_source} / {ours_source}）"
            )
    tail = f"\n…其余 {len(conflicts) - 10} 处冲突已省略" if len(conflicts) > 10 else ""
    return (
        f"合并 GameData/Person.bin 时检测到字段冲突（来源：{inc_source} 与 {ours_source}），已中止操作：\n"
        + "\n".join(lines)
        + tail
    )


def _merge_staged_entries(
    entries: list[StagedEntry],
    bundle: GlobalSessionBundle,
    *,
    mode: str,
    target_data_root: Path | None,
) -> tuple[dict[str, StagedEntry], bool]:
    """Deduplicate identical paths and 3-way merge GameData/Person.bin across Person & Map."""
    by_lower_path: dict[str, list[StagedEntry]] = {}
    canonical_rel: dict[str, str] = {}
    for ent in entries:
        norm = ent.rel_path.replace("\\", "/").lstrip("/")
        lkey = norm.lower()
        if lkey in canonical_rel and canonical_rel[lkey] != norm:
            raise GlobalMergeConflictError(
                f"检测到大小写冲突的目标路径：{canonical_rel[lkey]!r} 与 {norm!r}，无法安全合并。"
            )
        canonical_rel[lkey] = norm
        by_lower_path.setdefault(lkey, []).append(ent)

    merged_map: dict[str, StagedEntry] = {}
    merged_person = False

    for lkey, group in sorted(by_lower_path.items(), key=lambda kv: canonical_rel[kv[0]]):
        rel_path = canonical_rel[lkey]
        if len(group) == 1:
            ent = group[0]
            out_ent = StagedEntry(
                rel_path=rel_path,
                source=ent.source,
                kind=ent.kind,
                data=ent.data,
                equals_vanilla=ent.equals_vanilla,
                bin_file=ent.bin_file,
                base_bin=ent.base_bin,
                van_bin=ent.van_bin,
                sources=(ent.source,),
            )
        elif all(e.data == group[0].data for e in group[1:]):
            first = group[0]
            all_sources = tuple(dict.fromkeys(e.source for e in group))
            out_ent = StagedEntry(
                rel_path=rel_path,
                source=" / ".join(all_sources),
                kind=first.kind,
                data=first.data,
                equals_vanilla=first.equals_vanilla,
                bin_file=first.bin_file,
                base_bin=first.base_bin,
                van_bin=first.van_bin,
                sources=all_sources,
            )
            if rel_path == "GameData/Person.bin" and {SOURCE_PERSON, SOURCE_MAP}.issubset(set(all_sources)):
                merged_person = True
        elif (
            rel_path == "GameData/Person.bin"
            and len(group) == 2
            and {e.source for e in group} == {SOURCE_PERSON, SOURCE_MAP}
        ):
            p_ent = next(e for e in group if e.source == SOURCE_PERSON)
            m_ent = next(e for e in group if e.source == SOURCE_MAP)
            if p_ent.base_bin is None or m_ent.base_bin is None or p_ent.bin_file is None or m_ent.bin_file is None:
                raise GlobalMergeConflictError(
                    "无法安全合并 GameData/Person.bin：缺少用于三路合并的共同底稿或内存表结构。"
                )
            if gb.diff_bins(p_ent.base_bin, m_ent.base_bin).get("tables"):
                raise GlobalMergeConflictError(
                    "无法安全合并 GameData/Person.bin：角色与立绘和地图与关卡加载的底稿不一致，请先重新解析后再保存或导出。"
                )
            merged_bytes, m_info = ma.merge_bin_three_way(p_ent.base_bin, p_ent.bin_file, m_ent.bin_file)
            if m_info.get("conflicts"):
                raise GlobalMergeConflictError(
                    _format_person_merge_conflicts(
                        m_info["conflicts"],
                        inc_source=SOURCE_PERSON,
                        ours_source=SOURCE_MAP,
                        inc_bf=p_ent.bin_file,
                        ours_bf=m_ent.bin_file,
                        person_session=bundle.person_session,
                    )
                )
            mt.verify_raw_bin_bytes(merged_bytes)
            merged_bf = gb.read_bin(merged_bytes)
            van_bf = p_ent.van_bin or m_ent.van_bin
            out_ent = StagedEntry(
                rel_path=rel_path,
                source=f"{SOURCE_PERSON} + {SOURCE_MAP}",
                kind="bin",
                data=merged_bytes,
                equals_vanilla=_bin_equals(van_bf, merged_bf) if van_bf is not None else False,
                bin_file=merged_bf,
                base_bin=p_ent.base_bin,
                van_bin=van_bf,
                sources=(SOURCE_PERSON, SOURCE_MAP),
            )
            merged_person = True
        else:
            sources = ", ".join(dict.fromkeys(e.source for e in group))
            raise GlobalMergeConflictError(
                f"无法安全合并文件 {rel_path}：来源（{sources}）包含不同内容，已中止操作。"
            )

        # Save & Export: if Person.bin on current Mod disk changed since the loaded baseline
        # (e.g. single-page save on Person tab followed by Map edits), 3-way merge against disk or abort on conflict
        if (
            mode in ("save", "export")
            and target_data_root is not None
            and rel_path == "GameData/Person.bin"
            and out_ent.base_bin is not None
            and out_ent.bin_file is not None
        ):
            disk_p = _resolve_dest_in_data_root(target_data_root, rel_path)
            if disk_p.is_file():
                disk_bf = gb.read_bin(disk_p)
                if gb.diff_bins(out_ent.base_bin, disk_bf).get("tables"):
                    merged_bytes, m_info = ma.merge_bin_three_way(out_ent.base_bin, disk_bf, out_ent.bin_file)
                    if m_info.get("conflicts"):
                        raise GlobalMergeConflictError(
                            _format_person_merge_conflicts(
                                m_info["conflicts"],
                                inc_source="磁盘当前 Mod",
                                ours_source=out_ent.source,
                                inc_bf=disk_bf,
                                ours_bf=out_ent.bin_file,
                                person_session=bundle.person_session,
                            )
                        )
                    mt.verify_raw_bin_bytes(merged_bytes)
                    disk_merged_bf = gb.read_bin(merged_bytes)
                    out_ent = StagedEntry(
                        rel_path=rel_path,
                        source=out_ent.source,
                        kind="bin",
                        data=merged_bytes,
                        equals_vanilla=_bin_equals(out_ent.van_bin, disk_merged_bf)
                        if out_ent.van_bin is not None
                        else False,
                        bin_file=disk_merged_bf,
                        base_bin=out_ent.base_bin,
                        van_bin=out_ent.van_bin,
                        sources=out_ent.sources,
                    )

        merged_map[rel_path] = out_ent

    return merged_map, merged_person


class _LayeredDataView:
    """Resolve final RomFS GameData/Msg files in priority order: merged > current Mod > vanilla."""

    def __init__(
        self,
        bundle: GlobalSessionBundle,
        merged_map: dict[str, StagedEntry],
        *,
        mode: str,
        mod_data_root: Path | None,
    ) -> None:
        self.bundle = bundle
        self.merged_map = merged_map
        self.mode = mode
        self.van_base, self.van_gd = _resolve_vanilla_roots(bundle)
        self.mod_data_root = mod_data_root
        self.mod_gd = mp.resolve_mod_gamedata_dir(mod_data_root) if mod_data_root is not None else None
        self._bin_cache: dict[str, gb.BinFile | None] = {}

    def resolve_bin(self, gd_rel: str) -> gb.BinFile | None:
        if gd_rel in self._bin_cache:
            return self._bin_cache[gd_rel]
        rel = f"GameData/{gd_rel}"
        ent = self.merged_map.get(rel)
        result: gb.BinFile | None = None
        if ent is not None:
            if self.mode == "export" and ent.equals_vanilla:
                van_p = self.van_gd / gd_rel
                result = gb.read_bin(van_p) if van_p.is_file() else ent.van_bin
            else:
                result = ent.bin_file if ent.bin_file is not None else gb.read_bin(ent.data)
        elif self.mod_gd is not None and (self.mod_gd / gd_rel).is_file():
            result = gb.read_bin(self.mod_gd / gd_rel)
        elif (self.van_gd / gd_rel).is_file():
            result = gb.read_bin(self.van_gd / gd_rel)
        self._bin_cache[gd_rel] = result
        return result

    def resolve_table_ids(self, filenames: tuple[str, ...], table_name: str) -> set[str] | None:
        ids: set[str] = set()
        found = False
        for fn in filenames:
            bf = self.resolve_bin(fn)
            if bf is None:
                continue
            found = True
            tbl = bf.table(table_name)
            if tbl is not None:
                ids.update(r.key for r in tbl.rows if r.key)
        return ids if found else None

    def resolve_msg_texts(self, fname: str) -> dict[str, str] | None:
        rel = f"Msg/CNzh/{fname}"
        ent = self.merged_map.get(rel)
        if ent is not None:
            if not (self.mode == "export" and ent.equals_vanilla):
                doc = msbt.load_doc_bytes(ent.data, compressed=True)
                return jc._read_msg_state(doc)["texts"]
            van_p = msb.find_msg_file(self.van_base, fname)
            if van_p is not None and van_p.is_file():
                return jc._read_msg_state(msbt.load_doc(str(van_p)))["texts"]
            return None

        if self.mod_data_root is not None:
            mod_p = msb.find_msg_file(self.mod_data_root, fname)
            if mod_p is not None and mod_p.is_file():
                return jc._read_msg_state(msbt.load_doc(str(mod_p)))["texts"]

        van_p = msb.find_msg_file(self.van_base, fname)
        if van_p is not None and van_p.is_file():
            return jc._read_msg_state(msbt.load_doc(str(van_p)))["texts"]
        return None


def _find_deleted_skill_refs_in_final_bins(
    sid: str,
    final_bins: dict[str, gb.BinFile],
) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for fname, bf in sorted(final_bins.items()):
        for tbl in bf.tables:
            if tbl.kind == 1:
                for r_idx, r in enumerate(tbl.rows):
                    for field_name, val in r.values.items():
                        if skc.SkillSessionMixin._val_contains_token(val, sid):
                            desc = f"[{fname}/{tbl.name}] {r.key or f'#{r_idx}'}.{field_name}"
                            if desc not in seen:
                                seen.add(desc)
                                refs.append(desc)
            else:
                for grp in tbl.groups:
                    for r_idx, r in enumerate(grp.rows):
                        for field_name, val in r.values.items():
                            if skc.SkillSessionMixin._val_contains_token(val, sid):
                                desc = f"[{fname}/{tbl.name}/{grp.name}] #{r_idx}.{field_name}"
                                if desc not in seen:
                                    seen.add(desc)
                                    refs.append(desc)
    return refs


def _validate_merged_outputs(
    bundle: GlobalSessionBundle,
    merged_map: dict[str, StagedEntry],
    *,
    mode: str,
    mod_data_root: Path | None,
) -> list[str]:
    """Validate format and cross-session references against layered final state."""
    warnings: list[str] = []
    action_label = "保存全部" if mode == "save" else "统一导出 RomFS"

    # 1. Per-file binary / MSBT / JSON format verification
    for rel_path, ent in sorted(merged_map.items()):
        if ent.kind == "bin":
            try:
                mt.verify_raw_bin_bytes(ent.data)
                if ent.bin_file is None:
                    ent.bin_file = gb.read_bin(ent.data)
            except Exception as exc:
                raise GlobalValidationError(f"{rel_path} 二进制格式校验失败：{exc}") from exc
        elif ent.kind == "msbt":
            try:
                msbt.load_doc_bytes(ent.data, compressed=True)
            except Exception as exc:
                raise GlobalValidationError(f"{rel_path} 文本包格式校验失败：{exc}") from exc
        elif ent.kind == "terrain":
            try:
                obj = json.loads(ent.data.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("根节点必须为 JSON 对象")
            except Exception as exc:
                raise GlobalValidationError(f"{rel_path} 地形 JSON 校验失败：{exc}") from exc

    # 2. Growth.bin duplicate category validation
    growth_ent = merged_map.get("GameData/Growth.bin")
    if growth_ent is not None and growth_ent.bin_file is not None:
        g_dups = ma.validate_growth_list_categories(growth_ent.bin_file)
        if g_dups:
            desc = "；".join(f"{d['group']} ({d['row']} x{d['count']})" for d in g_dups[:5])
            raise GlobalValidationError(f"Growth.bin 成长表校验失败，分组存在重复类别：{desc}")

    # 3. Layered final-state resolution (merged > current Mod > vanilla)
    view = _LayeredDataView(bundle, merged_map, mode=mode, mod_data_root=mod_data_root)
    final_sids = view.resolve_table_ids(("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル")
    final_iids = view.resolve_table_ids(("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム")
    final_pids = view.resolve_table_ids(("Person.bin",), "個人")
    final_jids = view.resolve_table_ids(("Job.bin",), "兵種")
    final_rids = view.resolve_table_ids(("Job.bin",), "乗り物")
    final_legion_ids = view.resolve_table_ids(("Legion.bin",), "軍団兵")
    final_skill_bf = view.resolve_bin("Skill.bin")
    final_skill_bin_keys = msb.read_skill_keys(final_skill_bf)

    # 4. Job.bin / Job.msbt.zst validation via JobConfigSession.validate_for_export
    js = bundle.job_session
    if js is not None and ("GameData/Job.bin" in merged_map or "Msg/CNzh/Job.msbt.zst" in merged_map):
        final_job_bf = view.resolve_bin("Job.bin")
        final_job_msgs = view.resolve_msg_texts("Job.msbt.zst")
        val = js.validate_for_export(
            target_is_g0=False,
            candidate_job=final_job_bf,
            before_job=js.base_job,
            target_skill_ids=final_sids,
            target_item_ids=final_iids,
            target_person_ids=final_pids,
            target_msg_texts=final_job_msgs,
        )
        if val["errors"]:
            raise GlobalValidationError(
                f"{action_label} 兵种校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10])
            )
        warnings.extend(val.get("warnings", []))
        warnings.extend(val.get("historical_warnings", []))

    # 5. Deleted-skill blocker check against ALL layered final bins
    final_bins_map: dict[str, gb.BinFile] = {}
    for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
        bf = view.resolve_bin(fname)
        if bf is not None:
            final_bins_map[fname] = bf
    for rel_path, ent in merged_map.items():
        if rel_path.startswith("GameData/Dispos/") and ent.bin_file is not None:
            final_bins_map[rel_path[len("GameData/"):]] = ent.bin_file

    deleted_sids: set[str] = set()
    iss = bundle.item_skill_session
    if iss is not None:
        deleted_sids.update(iss._deleted_skill_ids)
        if iss.base_skill_bf is not None:
            deleted_sids.update(msb.read_skill_keys(iss.base_skill_bf) - final_skill_bin_keys)
    if mod_data_root is not None:
        mod_gd = mp.resolve_mod_gamedata_dir(mod_data_root)
        disk_sk_p = mod_gd / "Skill.bin"
        if disk_sk_p.is_file():
            try:
                disk_sk_keys = msb.read_skill_keys(gb.read_bin(disk_sk_p))
                deleted_sids.update(disk_sk_keys - final_skill_bin_keys)
            except Exception:
                pass
    deleted_sids -= final_skill_bin_keys

    for sid in sorted(deleted_sids):
        refs = _find_deleted_skill_refs_in_final_bins(sid, final_bins_map)
        if refs:
            preview = "\n".join(f"• {r}" for r in refs[:8])
            tail = f"\n…等共 {len(refs)} 处引用" if len(refs) > 8 else ""
            raise GlobalValidationError(
                f"特技 {sid} 仍被以下 {len(refs)} 处引用，已中止{action_label}：\n{preview}{tail}"
            )

    # 6. Existing session skill-reference validators against final_skill_bf
    if iss is not None:
        staged_item_bins: dict[str, gb.BinFile] = {}
        for fname in ("Item.bin", "Legion.bin", "Skill.bin"):
            ent = merged_map.get(f"GameData/{fname}")
            if ent is not None and ent.bin_file is not None:
                staged_item_bins[fname] = ent.bin_file
        if staged_item_bins:
            try:
                iss._validate_saved_refs_against_target_skills(staged_item_bins, final_skill_bf)
            except ValueError as exc:
                raise GlobalValidationError(str(exc)) from exc

    ps = bundle.person_session
    if ps is not None:
        staged_person_bins: dict[str, gb.BinFile] = {}
        for fname in ("Person.bin", "Growth.bin", "Costume.bin"):
            ent = merged_map.get(f"GameData/{fname}")
            if ent is not None and ent.bin_file is not None:
                staged_person_bins[fname] = ent.bin_file
        if staged_person_bins:
            try:
                ps._validate_target_skill_refs(staged_person_bins, final_skill_bf, action_label=action_label)
            except ValueError as exc:
                raise GlobalValidationError(str(exc)) from exc

    # 7. Newly introduced skill / job / item references across all staged bins
    eff_all_sids = final_sids if final_sids is not None else final_skill_bin_keys
    for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Costume.bin"):
        ent = merged_map.get(f"GameData/{fname}")
        if ent is None or ent.bin_file is None:
            continue
        cur_refs = skc.extract_bin_skill_refs(ent.bin_file, fname)
        base_refs = skc.extract_bin_skill_refs(ent.base_bin, fname) if ent.base_bin is not None else set()
        new_missing = sorted((cur_refs - base_refs) - eff_all_sids - _SKILL_SENTINELS)
        if new_missing:
            raise GlobalValidationError(
                f"{fname} 新增引用了不存在的特技：{', '.join(new_missing[:5])}"
            )

    person_ent = merged_map.get("GameData/Person.bin")
    if person_ent is not None and person_ent.bin_file is not None:
        pt = person_ent.bin_file.table("個人")
        bt = person_ent.base_bin.table("個人") if person_ent.base_bin is not None else None
        base_rows = {r.key: r for r in bt.rows if r.key} if bt is not None else {}
        if pt is not None:
            for r in pt.rows:
                if not r.key:
                    continue
                br = base_rows.get(r.key)
                if final_jids is not None:
                    cur_jid = str(r.values.get("兵種", "") or "")
                    base_jid = str(br.values.get("兵種", "") or "") if br is not None else ""
                    if cur_jid and cur_jid not in _JOB_SENTINELS and cur_jid != base_jid and cur_jid not in final_jids:
                        raise GlobalValidationError(
                            f"Person.bin 角色 {r.key}.兵種 引用了不存在的兵种：{cur_jid}"
                        )
                if final_iids is not None:
                    cur_drops = {str(x) for x in (r.values.get("落下アイテム", []) or []) if x}
                    base_drops = {str(x) for x in (br.values.get("落下アイテム", []) or []) if x} if br is not None else set()
                    bad_drops = sorted((cur_drops - base_drops) - final_iids - _ITEM_SENTINELS)
                    if bad_drops:
                        raise GlobalValidationError(
                            f"Person.bin 角色 {r.key}.落下アイテム 引用了不存在的道具：{', '.join(bad_drops[:5])}"
                        )

    if final_iids is not None or final_rids is not None or final_legion_ids is not None:
        for rel_path, ent in sorted(merged_map.items()):
            if not rel_path.startswith("GameData/Dispos/") or ent.bin_file is None:
                continue
            dt = ent.bin_file.table("配置")
            bt = ent.base_bin.table("配置") if ent.base_bin is not None else None
            if dt is None:
                continue
            base_gmap = {g.name: g for g in bt.groups} if bt is not None else {}
            for grp in dt.groups:
                bgrp = base_gmap.get(grp.name)
                for idx, row in enumerate(grp.rows):
                    brow = bgrp.rows[idx] if (bgrp is not None and idx < len(bgrp.rows)) else None
                    if final_iids is not None:
                        for ik, _dk in mc.ITEM_SLOTS:
                            cur_it = str(row.values.get(ik, "") or "")
                            base_it = str(brow.values.get(ik, "") or "") if brow is not None else ""
                            if cur_it and cur_it not in _ITEM_SENTINELS and cur_it != base_it and cur_it not in final_iids:
                                raise GlobalValidationError(
                                    f"{rel_path} ({grp.name}[{idx}].{ik}) 引用了不存在的道具：{cur_it}"
                                )
                    if final_rids is not None:
                        cur_rid = str(row.values.get("乗り物", "") or "")
                        base_rid = str(brow.values.get("乗り物", "") or "") if brow is not None else ""
                        if cur_rid and cur_rid not in _RIDE_SENTINELS and cur_rid != base_rid and cur_rid not in final_rids:
                            raise GlobalValidationError(
                                f"{rel_path} ({grp.name}[{idx}].乗り物) 引用了不存在的坐骑：{cur_rid}"
                            )
                    if final_legion_ids is not None:
                        cur_lid = str(row.values.get("軍団兵", "") or "")
                        base_lid = str(brow.values.get("軍団兵", "") or "") if brow is not None else ""
                        if cur_lid and cur_lid not in _LEGION_SENTINELS and cur_lid != base_lid and cur_lid not in final_legion_ids:
                            raise GlobalValidationError(
                                f"{rel_path} ({grp.name}[{idx}].軍団兵) 引用了不存在的军团兵：{cur_lid}"
                            )

    return warnings


# ---------------------------------------------------------------------------
# Preview summary (for confirmation dialog)
# ---------------------------------------------------------------------------

def _count_base_mod_copy_files(
    mod_data_root: Path | None,
    reverted_set: set[str],
    overwritten_set: set[str],
) -> int:
    if mod_data_root is None or not mod_data_root.is_dir():
        return 0
    reverted_lower = {p.lower() for p in reverted_set}
    overwritten_lower = {p.lower() for p in overwritten_set}
    cnt = 0
    for src in mod_data_root.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(mod_data_root)
        if is_excluded_base_mod_file(rel):
            continue
        rel_low = rel.as_posix().lower()
        if rel_low in reverted_lower or rel_low in overwritten_lower:
            continue
        cnt += 1
    return cnt


def preview_global_changes(bundle: GlobalSessionBundle) -> GlobalChangeSummary:
    """Inspect loaded sessions and return a deduplicated summary without touching disk."""
    entries, modules, _warnings = collect_staged_entries(bundle, mode="preview")
    if not entries:
        return GlobalChangeSummary(
            has_changes=False,
            modules=[],
            rel_paths=[],
            file_count=0,
            reverted_paths=[],
            has_person_both_sides=False,
            base_mod_copy_count=0,
        )

    rel_sources: dict[str, set[str]] = {}
    reverted_candidates: dict[str, bool] = {}
    for ent in entries:
        norm = ent.rel_path.replace("\\", "/").lstrip("/")
        rel_sources.setdefault(norm, set()).add(ent.source)
        reverted_candidates[norm] = reverted_candidates.get(norm, True) and ent.equals_vanilla

    rel_paths = sorted(rel_sources.keys())
    reverted_paths = sorted(p for p, eq in reverted_candidates.items() if eq)
    has_person_both = {SOURCE_PERSON, SOURCE_MAP}.issubset(rel_sources.get("GameData/Person.bin", set()))
    mod_root = _effective_mod_data_root(bundle)
    base_copy_cnt = _count_base_mod_copy_files(mod_root, set(reverted_paths), set(rel_paths))

    return GlobalChangeSummary(
        has_changes=True,
        modules=modules,
        rel_paths=rel_paths,
        file_count=len(rel_paths),
        reverted_paths=reverted_paths,
        has_person_both_sides=has_person_both,
        base_mod_copy_count=base_copy_cnt,
    )


# ---------------------------------------------------------------------------
# Stage 4: In-memory session synchronization (ONLY after in-place save)
# ---------------------------------------------------------------------------

def _sync_sessions_after_save(
    bundle: GlobalSessionBundle,
    merged_map: dict[str, StagedEntry],
    target_data_root: Path,
) -> None:
    target_gd = mp._find_child_dir_ci(target_data_root, "GameData") or (target_data_root / "GameData")
    final_person_ent = merged_map.get("GameData/Person.bin")
    final_person_bf = final_person_ent.bin_file if final_person_ent is not None else None

    # 1. Item / Skill shared session
    iss = bundle.item_skill_session
    if iss is not None:
        same_root = (
            iss.mod_data_root is not None
            and mp.resolve_mod_data_root(iss.mod_data_root).resolve() == target_data_root.resolve()
        )
        if same_root:
            iss.mod_gd = target_gd
        item_ent = merged_map.get("GameData/Item.bin")
        if item_ent is not None and item_ent.bin_file is not None:
            iss.cur_bf = copy.deepcopy(item_ent.bin_file)
            itbl = iss.cur_bf.table("アイテム")
            iss._rows = {r.key: r for r in itbl.rows if r.key} if itbl else {}
            iss.base_bf = copy.deepcopy(iss.cur_bf)
            iss._item_dirty = False
            if same_root:
                iss.mod_item_path = target_gd / "Item.bin"
                iss._base_disk_sha["Item.bin"] = hashlib.sha256(item_ent.data).hexdigest()

        leg_ent = merged_map.get("GameData/Legion.bin")
        if leg_ent is not None and leg_ent.bin_file is not None:
            iss.cur_legion_bf = copy.deepcopy(leg_ent.bin_file)
            iss.base_legion_bf = copy.deepcopy(iss.cur_legion_bf)
            iss._legion_dirty = False
            if same_root:
                iss.mod_legion_path = target_gd / "Legion.bin"
                iss._base_disk_sha["Legion.bin"] = hashlib.sha256(leg_ent.data).hexdigest()

        sk_ent = merged_map.get("GameData/Skill.bin")
        if sk_ent is not None and sk_ent.bin_file is not None:
            iss.cur_skill_bf = copy.deepcopy(sk_ent.bin_file)
            stbl = iss.cur_skill_bf.table("スキル")
            iss._skill_rows = {r.key: r for r in stbl.rows if r.key} if stbl else {}
            iss._rebuild_all_skills_list()
            iss.base_skill_bf = copy.deepcopy(iss.cur_skill_bf)
            iss._rebuild_skill_baseline_maps()
            iss._skill_dirty = False
            iss._deleted_skill_ids.clear()
            if same_root:
                iss.mod_skill_path = target_gd / "Skill.bin"
                iss._base_disk_sha["Skill.bin"] = hashlib.sha256(sk_ent.data).hexdigest()

        if "Msg/CNzh/Item.msbt.zst" in merged_map and iss.item_msg_doc is not None:
            iss._base_item_msgs = iss._read_doc_texts(iss.item_msg_doc)
            iss._base_item_msgs_plain = iss.item_msg_doc.get_texts(preserve_args=False)
            iss._base_item_arg_labels = iss.item_msg_doc.arg_labels()
            iss._base_item_arg_segments = iss._read_doc_arg_segments(iss.item_msg_doc)
            iss._msg_dirty = False
            if same_root:
                iss.mod_item_msg_path = _resolve_dest_in_data_root(target_data_root, "Msg/CNzh/Item.msbt.zst")

        if "Msg/CNzh/Skill.msbt.zst" in merged_map and iss.skill_msg_doc is not None:
            iss._base_skill_msgs = iss._read_doc_texts(iss.skill_msg_doc)
            iss._base_skill_msgs_plain = iss.skill_msg_doc.get_texts(preserve_args=False)
            iss._base_skill_arg_labels = iss.skill_msg_doc.arg_labels()
            iss._base_skill_arg_segments = iss._read_doc_arg_segments(iss.skill_msg_doc)
            iss._skill_msgs.update(iss._base_skill_msgs)
            iss._skill_msg_dirty = False
            if same_root:
                iss.mod_skill_msg_path = _resolve_dest_in_data_root(target_data_root, "Msg/CNzh/Skill.msbt.zst")

        iss._rebuild_baseline_maps()
        if sk_ent is not None or "Msg/CNzh/Skill.msbt.zst" in merged_map:
            iss._rebuild_skill_origin_cache()
        if final_person_bf is not None or "Msg/CNzh/Person.msbt.zst" in merged_map:
            iss._load_persons()
        iss._session_rev += 1

    # 2. Job session
    js = bundle.job_session
    if js is not None:
        same_root = (
            js.mod_data_root is not None
            and mp.resolve_mod_data_root(js.mod_data_root).resolve() == target_data_root.resolve()
        )
        if same_root:
            js.mod_gd = target_gd
            js.base_job = copy.deepcopy(js.cur_job)
            if js.cur_msg_doc is not None:
                js.base_msg_doc = copy.deepcopy(js.cur_msg_doc)
            js._created_msg_labels.clear()
            js._edited_msg_labels.clear()
            js._rebuild_baseline_maps()
            js._snapshot_dependency_baseline()
            js._recompute_dirty_flags()
            js._session_rev += 1

    # 3. Person session (receives merged Person.bin even if only Map edited it)
    ps = bundle.person_session
    if ps is not None:
        same_root = (
            ps.mod_data_root is not None
            and mp.resolve_mod_data_root(ps.mod_data_root).resolve() == target_data_root.resolve()
        )
        if same_root:
            ps.mod_gd = target_gd
        if final_person_bf is not None:
            ps.cur_bins["person"] = copy.deepcopy(final_person_bf)
            ps.base_bins["person"] = copy.deepcopy(final_person_bf)
            ps.dirty_bins["person"] = False
        if same_root:
            ps._commit_in_memory_baseline()
            ps.forked_fid_sources.clear()
            ps._absorb_live_skill_keys()
            if js is not None:
                ps.refresh_job_references()

    # 4. Map session (receives merged Person.bin even if only Person edited it, including cached rows)
    ms = bundle.map_session
    if ms is not None:
        for rel_path, ent in merged_map.items():
            if rel_path.startswith("GameData/") and ent.kind == "bin" and ent.bin_file is not None:
                gd_rel = rel_path[len("GameData/"):]
                if gd_rel in ms._cur_bins or gd_rel in ms._dirty_bins:
                    ms._cur_bins[gd_rel] = copy.deepcopy(ent.bin_file)
                    ms._base_bins[gd_rel] = copy.deepcopy(ent.bin_file)
        for rel in list(ms._dirty_bins):
            if rel in ms._cur_bins:
                ms._base_bins[rel] = copy.deepcopy(ms._cur_bins[rel])
        ms._dirty_bins.clear()

        for fname in list(ms._dirty_terrains):
            if fname in ms._cur_terrains:
                ms._base_terrains[fname] = copy.deepcopy(ms._cur_terrains[fname])
        ms._dirty_terrains.clear()

        if "GameData/BattleField.bin" in merged_map:
            ms._stages = None
        ms.catalog = mc.GameCatalog(
            ms.vanilla_root,
            ms.mod_romfs,
            job_session=ms.catalog._job_session,
        )
        ms._edit_seq += 1


# ---------------------------------------------------------------------------
# Stage 3A: In-place Save All to active plain Mod
# ---------------------------------------------------------------------------

def save_all_to_mod_dir(
    bundle: GlobalSessionBundle,
    *,
    target_data_root: Path | None = None,
) -> dict[str, Any]:
    """Atomically save all applied changes from loaded sessions back to the active plain Mod."""
    data_root, van_base, van_gd, romfs_root = _validate_save_target(bundle, target_data_root)
    van_inodes = _collect_protected_inodes(bundle, van_base, van_gd, romfs_root)

    with mp.project_export_lock(data_root):
        entries, modules, collect_warnings = collect_staged_entries(
            bundle,
            mode="save",
            target_data_root=data_root,
        )
        if not entries:
            return {
                "target": data_root,
                "files": [],
                "rel_paths": [],
                "modules": [],
                "warnings": [],
                "merged_person": False,
                "no_changes": True,
            }

        merged_map, merged_person = _merge_staged_entries(
            entries,
            bundle,
            mode="save",
            target_data_root=data_root,
        )
        val_warnings = _validate_merged_outputs(
            bundle,
            merged_map,
            mode="save",
            mod_data_root=data_root,
        )

        staged: list[tuple[Path, bytes]] = []
        updated_files: list[str] = []
        for rel_path, ent in sorted(merged_map.items()):
            dest = _resolve_dest_in_data_root(data_root, rel_path)
            _ensure_not_vanilla_file_global(dest, "保存全部", van_inodes, van_base, van_gd, romfs_root)
            staged.append((dest, ent.data))
            updated_files.append(str(dest))

        msb.commit_staged_files_with_backup(staged)

        # Stage 4: Sync session baselines ONLY after commit succeeded
        _sync_sessions_after_save(bundle, merged_map, data_root)

        return {
            "target": data_root,
            "files": updated_files,
            "rel_paths": sorted(merged_map.keys()),
            "modules": modules,
            "warnings": collect_warnings + val_warnings,
            "merged_person": merged_person,
            "no_changes": False,
        }


# ---------------------------------------------------------------------------
# Stage 3B: Unified RomFS Export (sibling temp build, single base copy, atomic delivery)
# ---------------------------------------------------------------------------

def _write_staged_blob(dest: Path, blob: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)


def export_unified_romfs(
    bundle: GlobalSessionBundle,
    selected_dir: Path,
) -> dict[str, Any]:
    """Export a single playable `romfs/` layer containing base Mod + all applied session edits.

    Never mutates loaded sessions, dirty flags, or the source Mod directory.
    """
    raw_dir, out_romfs, deliver_into_selected = validate_export_target_dir(bundle, selected_dir)
    van_base, van_gd = _resolve_vanilla_roots(bundle)
    romfs_root = _effective_romfs_root(bundle)
    src_mod = _effective_mod_data_root(bundle)
    van_inodes = _collect_protected_inodes(bundle, van_base, van_gd, romfs_root)

    entries, modules, collect_warnings = collect_staged_entries(
        bundle,
        mode="export",
        target_data_root=src_mod,
    )
    if not entries:
        return {
            "target": out_romfs,
            "files": [],
            "rel_paths": [],
            "reverted_paths": [],
            "copied_base_files": 0,
            "modules": [],
            "warnings": [],
            "merged_person": False,
            "no_changes": True,
        }

    merged_map, merged_person = _merge_staged_entries(
        entries,
        bundle,
        mode="export",
        target_data_root=src_mod,
    )
    val_warnings = _validate_merged_outputs(
        bundle,
        merged_map,
        mode="export",
        mod_data_root=src_mod,
    )

    reverted_paths = sorted(rel for rel, ent in merged_map.items() if ent.equals_vanilla)
    reverted_set = set(reverted_paths)
    writes_map = {rel: ent for rel, ent in merged_map.items() if not ent.equals_vanilla}

    # Build in sibling temporary directory so raw_dir stays untouched until atomic delivery
    raw_dir_existed = raw_dir.exists()
    tmp_parent = raw_dir.parent
    tmp_parent.mkdir(parents=True, exist_ok=True)
    tmp_stage = Path(tempfile.mkdtemp(dir=tmp_parent, prefix=".fefw-export-"))
    stage_romfs = tmp_stage / "romfs"
    created_raw_dir = False
    face_warnings: list[str] = []
    copied_base_files = 0
    written_rel_paths: list[str] = []

    try:
        stage_romfs.mkdir(parents=True, exist_ok=True)

        reverted_lower = {p.lower() for p in reverted_set}
        writes_lower = {p.lower() for p in writes_map}

        # 1. Single-pass copy of source Mod files (excluding backups, temps, and reverted-to-vanilla files)
        if src_mod is not None and src_mod.is_dir():
            for src in sorted(src_mod.rglob("*")):
                if not src.is_file():
                    continue
                rel = src.relative_to(src_mod)
                if is_excluded_base_mod_file(rel):
                    continue
                rel_posix = rel.as_posix()
                rel_low = rel_posix.lower()
                if rel_low in reverted_lower:
                    continue
                # Skip files that will be overwritten directly by writes_map
                if rel_low in writes_lower:
                    continue
                dest = stage_romfs / rel
                _ensure_not_vanilla_file_global(dest, "统一导出 RomFS", van_inodes, van_base, van_gd, romfs_root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                copied_base_files += 1

        # 2. Write all merged non-vanilla files into stage_romfs
        for rel_path, ent in sorted(writes_map.items()):
            dest = stage_romfs / rel_path
            _ensure_not_vanilla_file_global(dest, "统一导出 RomFS", van_inodes, van_base, van_gd, romfs_root)
            _write_staged_blob(dest, ent.data)
            written_rel_paths.append(rel_path)

        # 3. Clone forked Face*.arc.zst textures into stage_romfs (base Mod arcs already copied above)
        ps = bundle.person_session
        if ps is not None and _active_forked_fids(ps):
            face_writes, _face_cnt, fw = ps._build_forked_face_arc_writes(
                stage_romfs,
                carry_existing_mod_arcs=False,
            )
            face_warnings.extend(fw)
            for dest, blob in face_writes:
                _ensure_not_vanilla_file_global(dest, "统一导出 RomFS", van_inodes, van_base, van_gd, romfs_root)
                _write_staged_blob(dest, blob)
                rel_posix = dest.relative_to(stage_romfs).as_posix()
                if rel_posix not in written_rel_paths:
                    written_rel_paths.append(rel_posix)

        # Verify no double romfs/romfs nesting
        if any(p.name.lower() == "romfs" for p in stage_romfs.iterdir()):
            raise GlobalPathError("检测到非法双层 romfs/romfs 目录结构，已中止导出。")

        # 4. Atomic delivery after all staging and validation succeeded
        if not raw_dir.exists():
            raw_dir.mkdir(parents=True, exist_ok=True)
            created_raw_dir = True

        if deliver_into_selected:
            mp._replace_dir_contents_preserving_root(raw_dir, stage_romfs)
        else:
            if out_romfs.exists():
                raise GlobalPathError(f"导出目标路径已存在：{out_romfs}")
            os.replace(stage_romfs, out_romfs)

        return {
            "target": out_romfs,
            "files": [str(out_romfs / rel) for rel in sorted(written_rel_paths)],
            "rel_paths": sorted(written_rel_paths),
            "reverted_paths": reverted_paths,
            "copied_base_files": copied_base_files,
            "modules": modules,
            "warnings": collect_warnings + val_warnings + face_warnings,
            "merged_person": merged_person,
            "no_changes": False,
        }
    except BaseException:
        if created_raw_dir and not raw_dir_existed:
            shutil.rmtree(raw_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)
