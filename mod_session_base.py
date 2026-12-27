"""mod_session_base.py - Shared safety guards, atomic I/O, G0 metadata staging, and export helpers.

Consolidates cross-session plumbing previously duplicated across item_config.py,
job_config.py, person_config.py, and map_config.py:
- Hashing, atomic numbered backups, and 2-phase atomic staged commits with rollback
- Vanilla / read-only RomFS directory & hardlink/symlink inode protection
- Strict G0 Mod directory classification (complete vs incomplete vs none)
- Unified G0 .bin.plan / .msbt.zst.plan / resources.bin / resource-manifest.json staging
- Shared MSBT Zstd/3-way-merge, Spine portrait staging, project manifest, and cached table-ID helpers
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Iterable, Protocol, TypeVar

import g0_plan
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import msbt

DEFAULT_G0_PLAN_NAMES: tuple[str, ...] = (
    "Item.bin.plan",
    "Item.msbt.zst.plan",
    "Skill.bin.plan",
    "Skill.msbt.zst.plan",
    "Legion.bin.plan",
    "Job.bin.plan",
    "Job.msbt.zst.plan",
    "Person.bin.plan",
    "Person.msbt.zst.plan",
    "Growth.bin.plan",
    "AssetTable.bin.plan",
    "Profile.bin.plan",
    "Reliance.bin.plan",
    "Costume.bin.plan",
)


# ---------------------------------------------------------------------------
# Low-level hashing, filesystem identity, backups & atomic commit
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def file_sha256_hex(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dir_fs_id(path: Path) -> tuple[int, int]:
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


def same_fs_entry(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def is_same_or_within_fs(cand: Path, base: Path) -> bool:
    if not base.exists():
        return False
    cur = cand
    while True:
        if cur.exists():
            try:
                if os.path.samefile(cur, base):
                    return True
            except OSError:
                pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def backup_file(path: Path, suffix: str = ".bak") -> Path | None:
    """Create a .bak (or .bakN) backup atomically; clean up partial files on failure."""
    if not path.is_file():
        return None
    bak = path.with_name(path.name + suffix)
    idx = 1
    while bak.exists():
        bak = path.with_name(f"{path.name}{suffix}{idx}")
        idx += 1
    tmp_bak = path.with_name(f".{bak.name}.tmp-{os.getpid()}")
    try:
        shutil.copy2(path, tmp_bak)
        os.replace(tmp_bak, bak)
    except Exception:
        tmp_bak.unlink(missing_ok=True)
        bak.unlink(missing_ok=True)
        raise
    return bak


def commit_staged_files_with_backup(staged: list[tuple[Path, bytes]]) -> None:
    """Two-phase atomic write with per-file .bak backups and full rollback on failure."""
    if not staged:
        return
    tmp_paths: list[tuple[Path, Path]] = []
    backups: list[tuple[Path, Path | None]] = []
    # Record each replacement attempt BEFORE calling os.replace so even an
    # interrupt landing right after os.replace completes still rolls back.
    attempted: list[list[Any]] = []  # [dest, tp, bak, confirmed]
    try:
        for idx, (dest, blob) in enumerate(staged):
            dest.parent.mkdir(parents=True, exist_ok=True)
            tp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}-{idx}")
            tmp_paths.append((dest, tp))
            tp.write_bytes(blob)
        for dest, tp in tmp_paths:
            bak = backup_file(dest)
            backups.append((dest, bak))
            rec: list[Any] = [dest, tp, bak, False]
            attempted.append(rec)
            os.replace(tp, dest)
            rec[3] = True
    except BaseException as commit_exc:
        rollback_errors: list[str] = []
        preserved_backups: list[Path] = []
        restored_backups: set[Path] = set()
        attempted_dests: set[Path] = {rec[0] for rec in attempted}

        # Snapshot temp-file presence BEFORE cleanup so we can tell whether an
        # in-flight os.replace(tp, dest) for a brand-new file already consumed tp.
        tp_existed_before_cleanup: dict[Path, bool] = {}
        for _d, tp in tmp_paths:
            try:
                tp_existed_before_cleanup[tp] = tp.exists()
            except OSError:
                tp_existed_before_cleanup[tp] = False

        for _d, tp in tmp_paths:
            try:
                tp.unlink(missing_ok=True)
            except OSError as tmp_exc:
                rollback_errors.append(f"清理临时文件 {tp} 失败: {tmp_exc}")

        for dest, tp, bak, confirmed in reversed(attempted):
            if bak is not None:
                if not bak.is_file():
                    rollback_errors.append(f"恢复 {dest} 失败: 备份文件缺失 ({bak})")
                    continue
                try:
                    shutil.copy2(bak, dest)
                    restored_backups.add(bak)
                except BaseException as rb_exc:
                    preserved_backups.append(bak)
                    rollback_errors.append(f"恢复 {dest} 失败（已保留原始备份 {bak}）: {rb_exc}")
            else:
                # Brand-new target (no pre-existing file): remove only when
                # replacement was confirmed or tp was already consumed by os.replace.
                replace_completed = bool(confirmed or not tp_existed_before_cleanup.get(tp, True))
                if replace_completed:
                    try:
                        dest.unlink(missing_ok=True)
                    except BaseException as rb_exc:
                        rollback_errors.append(f"清理新增文件 {dest} 失败: {rb_exc}")

        preserved_set = set(preserved_backups)
        for dest, bak in reversed(backups):
            if bak is None or bak in preserved_set:
                continue
            if bak in restored_backups or dest not in attempted_dests:
                try:
                    if bak.is_file():
                        bak.unlink(missing_ok=True)
                except OSError:
                    pass

        if rollback_errors:
            backup_note = (
                f"；已保留备份: {', '.join(str(p) for p in preserved_backups)}"
                if preserved_backups
                else ""
            )
            raise RuntimeError(
                f"写入失败 ({commit_exc})，回滚过程中出现错误{backup_note}；详情: {'; '.join(rollback_errors)}"
            ) from commit_exc
        raise


def find_msg_file(root: Path | None, filename: str, *, lang: str = "CNzh") -> Path | None:
    """Locate `<filename>` under standard FEFW Msg/CNzh, CNzh, romfs/Msg/CNzh, or g0-data/Msg/CNzh layouts."""
    if root is None:
        return None
    for cand in (
        root / "Msg" / lang / filename,
        root / lang / filename,
        root / "romfs" / "Msg" / lang / filename,
        root / "g0-data" / "Msg" / lang / filename,
    ):
        if cand.is_file():
            return cand
    return None


def compress_msbt_bytes(raw_msbt: bytes, *, level: int = 19) -> bytes:
    import zstandard
    return zstandard.ZstdCompressor(level=level).compress(raw_msbt)


def compress_msbt_doc(doc: msbt.MsbtDocument, *, level: int = 19) -> bytes:
    return compress_msbt_bytes(doc.to_bytes(), level=level)


def decompress_zstd(raw: bytes) -> bytes:
    import zstandard
    return zstandard.ZstdDecompressor().decompressobj().decompress(raw)


# Module-level mtime+size cache for read-only GameData table ID lookups
_TABLE_IDS_FILE_CACHE: dict[tuple[str, int, int, str], frozenset[str]] = {}


def read_table_ids_cached(path: Path, table_name: str) -> frozenset[str]:
    try:
        st = path.stat()
    except OSError:
        return frozenset()
    key = (str(path.resolve()), st.st_mtime_ns, st.st_size, table_name)
    cached = _TABLE_IDS_FILE_CACHE.get(key)
    if cached is not None:
        return cached
    tbl = gb.read_bin(path).table(table_name)
    res = frozenset(r.key for r in tbl.rows if r.key) if tbl is not None else frozenset()
    _TABLE_IDS_FILE_CACHE[key] = res
    return res


def read_skill_keys(bf: gb.BinFile | None) -> set[str]:
    if bf is None:
        return set()
    tbl = bf.table("スキル")
    return {r.key for r in tbl.rows if r.key} if tbl is not None else set()


# ---------------------------------------------------------------------------
# G0 Mod directory classification & vanilla / RomFS protection guards
# ---------------------------------------------------------------------------

def classify_g0_dir(
    *paths: Path | None,
    plan_names: tuple[str, ...] = DEFAULT_G0_PLAN_NAMES,
) -> tuple[str, Path | None, str]:
    """Classify whether any target path (or its symlink realpath / ancestors) belongs to a G0 Mod.

    Returns `(state, pack_root, reason)` where `state` is `"complete"`, `"incomplete"`, or `"none"`.
    """
    direct_dirs: set[Path] = set()
    candidate_dirs: list[Path] = []
    seen_dirs: set[Path] = set()

    def _as_dir(p: Path) -> Path:
        if p.is_dir():
            return p
        if p.is_file() or p.suffix.lower() in (".bin", ".zst", ".json", ".plan"):
            return p.parent
        return p

    def _add_dir_chain(p: Path, *, is_direct: bool = False) -> None:
        for base in (p, p.resolve()):
            cur = _as_dir(base)
            if is_direct:
                direct_dirs.add(cur)
            for _ in range(4):
                if cur not in seen_dirs:
                    seen_dirs.add(cur)
                    candidate_dirs.append(cur)
                if cur.parent == cur:
                    break
                cur = cur.parent

    for raw_p in paths:
        if raw_p is None:
            continue
        _add_dir_chain(raw_p, is_direct=True)
        if raw_p.is_dir():
            for sub_name in ("GameData", "Msg", "g0-data"):
                sub = raw_p / sub_name
                if sub.exists() or sub.is_symlink():
                    _add_dir_chain(sub, is_direct=False)

    g0_data_candidates: list[Path] = []
    markers: list[str] = []
    for d in candidate_dirs:
        if d.name.lower() == "g0-data":
            g0_data_candidates.append(d)
            markers.append(f"g0-data 目录 ({d})")
        if (d / "resources.bin").is_file():
            markers.append(f"resources.bin ({d / 'resources.bin'})")
            if d not in g0_data_candidates:
                g0_data_candidates.append(d)
        if d in direct_dirs:
            if (d / "resource-manifest.json").is_file():
                markers.append(f"resource-manifest.json ({d / 'resource-manifest.json'})")
                if (d / "g0-data").is_dir() and (d / "g0-data") not in g0_data_candidates:
                    g0_data_candidates.append(d / "g0-data")
            if (d / "g0-data").is_dir():
                markers.append(f"g0-data 子目录 ({d / 'g0-data'})")
                if (d / "g0-data") not in g0_data_candidates:
                    g0_data_candidates.append(d / "g0-data")
        for plan_name in plan_names:
            if (d / plan_name).is_file():
                markers.append(f"{plan_name} ({d / plan_name})")

    if not markers:
        return ("none", None, "")

    for gd_root in g0_data_candidates:
        gd_res = gd_root.resolve()
        if (
            gd_res.name.lower() == "g0-data"
            and (gd_res / "resources.bin").is_file()
            and (gd_res.parent / "resource-manifest.json").is_file()
        ):
            return ("complete", gd_res.parent, "")

    missing: list[str] = []
    has_manifest = any(
        (d / "resource-manifest.json").is_file()
        for d in list(candidate_dirs) + [g.resolve().parent for g in g0_data_candidates]
    )
    if not has_manifest:
        missing.append("外围 resource-manifest.json")
    if not any((d / "resources.bin").is_file() for d in candidate_dirs):
        missing.append("g0-data/resources.bin")
    if not any(d.name.lower() == "g0-data" for d in candidate_dirs):
        missing.append("g0-data 目录结构")
    miss_txt = "、".join(missing) or "完整 G0 目录结构"
    return (
        "incomplete",
        None,
        f"检测到 G0 Mod 标记（{markers[0]}），但缺少 {miss_txt}；"
        "为防止破坏 G0 .plan 与 resources.bin 一致性，拒绝按普通 RomFS 写入。",
    )


def detect_g0_pack_root_loose(data_root: Path | None) -> Path | None:
    """Loose G0 pack root detection (matches synthetic G0 test dirs that omit resource-manifest.json)."""
    if data_root is None:
        return None
    if data_root.name.lower() == "g0-data":
        return data_root.parent
    if (data_root / "resources.bin").is_file() or (data_root.parent / "resource-manifest.json").is_file():
        return data_root.parent
    return None


def detect_mod_pack_root(
    data_root: Path | None,
    *,
    extra_probe: Path | None = None,
    plan_names: tuple[str, ...] = DEFAULT_G0_PLAN_NAMES,
) -> Path | None:
    if data_root is None:
        return None
    probes: list[Path | None] = [data_root, data_root / "GameData", extra_probe]
    state, pack_root, _reason = classify_g0_dir(*probes, plan_names=plan_names)
    return pack_root if state == "complete" else None


def is_g0_target_dir(
    *paths: Path | None,
    plan_names: tuple[str, ...] = DEFAULT_G0_PLAN_NAMES,
) -> bool:
    state, _pack_root, _reason = classify_g0_dir(*paths, plan_names=plan_names)
    return state != "none"


def protected_roots(
    van_base_root: Path,
    van_gd: Path,
    romfs_root: Path | None = None,
    *,
    protect_romfs: bool = True,
    include_romfs_root: bool = True,
) -> list[Path]:
    roots: list[Path] = [
        van_gd,
        van_base_root / "CNzh",
        van_base_root / "Msg" / "CNzh",
        van_base_root / "Layout" / "Textures",
        van_base_root / "UI" / "Face",
    ]
    if protect_romfs and romfs_root is not None:
        if include_romfs_root:
            roots.append(romfs_root)
        roots.extend([
            romfs_root / "GameData",
            romfs_root / "Msg" / "CNzh",
            romfs_root / "Layout" / "Textures",
            romfs_root / "UI" / "Face",
        ])
    return roots


def collect_file_inodes(
    roots: list[Path],
    extra_files: tuple[Path | None, ...] = (),
) -> set[tuple[int, int]]:
    inodes: set[tuple[int, int]] = set()
    for fpath in extra_files:
        if fpath is not None and fpath.exists():
            try:
                st = os.stat(fpath)
                inodes.add((st.st_dev, st.st_ino))
            except OSError:
                pass
    for root in roots:
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                    inodes.add((st.st_dev, st.st_ino))
                except OSError:
                    pass
    return inodes


def ensure_not_protected_dir(
    target_dir: Path,
    label: str,
    van_base_root: Path,
    van_gd: Path,
    romfs_root: Path | None = None,
    *,
    protect_romfs: bool = True,
    forbid_ancestor: bool = False,
) -> None:
    t_res = target_dir.resolve()
    van_root_res = van_base_root.resolve()
    if t_res == van_root_res or (forbid_ancestor and t_res in van_root_res.parents):
        raise ValueError(f"禁止直接覆盖原版目录（{label}）：{target_dir}")
    for van_sub in protected_roots(van_base_root, van_gd, None, protect_romfs=False):
        v_res = van_sub.resolve()
        if t_res == v_res or v_res in t_res.parents or (forbid_ancestor and t_res in v_res.parents):
            raise ValueError(f"禁止直接覆盖原版受保护目录（{label}）：{target_dir}")
    if protect_romfs and romfs_root is not None:
        r_res = romfs_root.resolve()
        if t_res == r_res or r_res in t_res.parents or (forbid_ancestor and t_res in r_res.parents):
            raise ValueError(
                f"禁止覆盖只读游戏素材目录 (RomFS)（{label}）：{target_dir} 与当前只读素材源目录冲突；"
                "如确需写入该目录，请先在「设置游戏素材目录 (RomFS)…」中清除或更换素材源配置。"
            )


def ensure_not_vanilla_file(
    dest: Path,
    label: str,
    van_inodes: set[tuple[int, int]],
    van_base_root: Path,
    van_gd: Path,
    romfs_root: Path | None = None,
    *,
    protect_romfs: bool = True,
) -> None:
    res = dest.resolve()
    van_root_res = van_base_root.resolve()
    if res == van_root_res or res.parent == van_root_res:
        raise ValueError(f"禁止覆盖原版目录文件（{label}）：{dest}")
    for van_sub in protected_roots(van_base_root, van_gd, None, protect_romfs=False):
        v_res = van_sub.resolve()
        if res == v_res or v_res in res.parents:
            raise ValueError(f"禁止覆盖原版受保护文件（{label}）：{dest}")
    if protect_romfs and romfs_root is not None:
        r_res = romfs_root.resolve()
        if res == r_res or r_res in res.parents:
            raise ValueError(f"禁止覆盖只读游戏素材目录 (RomFS) 文件（{label}）：{dest}")
    if dest.exists():
        try:
            st = dest.stat()
            if (st.st_dev, st.st_ino) in van_inodes:
                raise ValueError(f"禁止通过硬链接/符号链接覆盖原版或只读 RomFS 文件（{label}）：{dest}")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Unified G0 incremental metadata staging (.plan + resources.bin + manifest)
# ---------------------------------------------------------------------------

def stage_g0_metadata(
    pack_root: Path,
    data_root: Path,
    *,
    bin_entries: list[tuple[str, Path, Path, bytes]] = (),  # type: ignore[assignment]
    msg_entries: list[tuple[str, Path | None, Path, bytes, bytes | None]] = (),  # type: ignore[assignment]
    enforce_native_compat: bool = False,
    verify_manifest_paths: bool = True,
    missing_res_hint: str = "",
) -> list[tuple[Path, bytes]]:
    """Generate & validate `.plan`, `resources.bin`, and `resource-manifest.json` in memory.

    - `bin_entries`: `(vpath, van_bin_path, dest_bin_path, mod_bin_bytes)`
    - `msg_entries`: `(vpath, van_msg_path, dest_msg_path, zstd_msg_bytes, raw_msbt_bytes_or_None)`
    """
    staged: list[tuple[Path, bytes]] = []
    new_hashes: dict[str, tuple[bytes, int, int]] = {}
    expected_base_hashes: dict[str, bytes] = {}
    expected_paths: dict[str, tuple[str, str]] = {}
    pack_res = pack_root.resolve()

    def _rel_in_pack(p: Path) -> str:
        try:
            return p.relative_to(pack_root).as_posix()
        except ValueError:
            return p.resolve().relative_to(pack_res).as_posix()

    for vpath, van_path, dest_path, mod_bytes in bin_entries:
        if not van_path.is_file():
            raise FileNotFoundError(f"缺少原版基线文件，无法生成 G0 增量计划: {van_path}")
        van_bytes = van_path.read_bytes()
        expected_base_hashes[vpath] = sha256_bytes(van_bytes)
        if enforce_native_compat:
            plan = g0_plan.ensure_g0_native_compatible(van_bytes, mod_bytes, rel_path=vpath)
        else:
            plan = g0_plan.plan_table(van_bytes, mod_bytes)
        plan_bytes = g0_plan.encode_table_plan(plan)
        plan_dest = dest_path.with_name(dest_path.name + ".plan")
        staged.append((plan_dest, plan_bytes))
        new_hashes[vpath] = (sha256_bytes(mod_bytes), len(mod_bytes), len(plan_bytes))
        expected_paths[vpath] = (_rel_in_pack(dest_path), _rel_in_pack(plan_dest))

    for vpath, van_msg_path, dest_msg_path, zblob, raw_msbt in msg_entries:
        if van_msg_path is None or not van_msg_path.is_file():
            raise FileNotFoundError(f"缺少原版 {vpath}，无法生成 G0 文本增量计划")
        van_raw = decompress_zstd(van_msg_path.read_bytes())
        mod_raw = raw_msbt if raw_msbt is not None else decompress_zstd(zblob)
        expected_base_hashes[vpath] = sha256_bytes(van_raw)
        mplan = g0_plan.encode_message_plan(g0_plan.plan_message(van_raw, mod_raw))
        mplan_dest = dest_msg_path.with_name(dest_msg_path.name + ".plan")
        staged.append((mplan_dest, mplan))
        new_hashes[vpath] = (sha256_bytes(zblob), len(zblob), len(mplan))
        expected_paths[vpath] = (_rel_in_pack(dest_msg_path), _rel_in_pack(mplan_dest))

    if not new_hashes:
        return staged

    res_bin = data_root / "resources.bin"
    if not res_bin.is_file():
        raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin: {res_bin}")
    res_out, matched = g0_plan.patch_resources_bin(
        res_bin.read_bytes(),
        {vp: h for vp, (h, _bl, _pl) in new_hashes.items()},
        expected_base_hashes=expected_base_hashes,
        expected_paths=expected_paths,
    )
    missing_res = sorted(set(new_hashes) - matched)
    if missing_res:
        hint = f"（{missing_res_hint}）" if missing_res_hint else ""
        raise ValueError(f"resources.bin 缺少对应条目，无法完成 G0 同步{hint}: {', '.join(missing_res)}")
    staged.append((res_bin, res_out))

    manifest_path = pack_root / "resource-manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = manifest.get("files")
        if not isinstance(files, list):
            raise ValueError("resource-manifest.json 格式无效：缺少 files 列表")
        matched_manifest: set[str] = set()
        for ent in files:
            vp = ent.get("path")
            if vp in new_hashes:
                if verify_manifest_paths:
                    exp_src, exp_plan = expected_paths[vp]
                    if "source" in ent and str(ent["source"]).replace("\\", "/") != exp_src:
                        raise ValueError(
                            f"resource-manifest.json 源文件路径与写入目标不一致 ({vp})："
                            f"清单={ent['source']!r}，实际={exp_src!r}"
                        )
                    if "plan" in ent and str(ent["plan"]).replace("\\", "/") != exp_plan:
                        raise ValueError(
                            f"resource-manifest.json 计划路径与写入目标不一致 ({vp})："
                            f"清单={ent['plan']!r}，实际={exp_plan!r}"
                        )
                digest, b_len, p_len = new_hashes[vp]
                ent["source_sha256"] = digest.hex()
                if "bytes" in ent:
                    ent["bytes"] = b_len
                if "plan_bytes" in ent:
                    ent["plan_bytes"] = p_len
                matched_manifest.add(vp)
        missing_manifest = sorted(set(new_hashes) - matched_manifest)
        if missing_manifest:
            raise ValueError(f"resource-manifest.json 缺少对应条目: {', '.join(missing_manifest)}")
        staged.append(
            (manifest_path, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        )

    return staged


# ---------------------------------------------------------------------------
# Shared MSBT 3-way merge, Spine portrait staging, and project manifest utils
# ---------------------------------------------------------------------------

def _arg_msg_sig(
    key: str,
    texts: dict[str, str],
    arg_labels: set[str],
    arg_segments: dict[str, list[str | int]],
) -> tuple[Any, ...] | None:
    if key not in texts:
        return None
    return (texts[key], key in arg_labels, arg_segments.get(key))


def reconcile_first_export_arg_msg_baseline(
    van_t: dict[str, str],
    van_a: set[str],
    van_s: dict[str, list[str | int]],
    base_t: dict[str, str],
    base_a: set[str],
    base_s: dict[str, list[str | int]],
    disk_t: dict[str, str],
    disk_a: set[str],
    disk_s: dict[str, list[str | int]],
    *,
    has_disk: bool,
) -> tuple[dict[str, str], set[str], dict[str, list[str | int]]]:
    prev_t: dict[str, str] = {}
    prev_a: set[str] = set()
    prev_s: dict[str, list[str | int]] = {}
    for k in set(van_t) | set(base_t) | set(disk_t):
        if has_disk and _arg_msg_sig(k, disk_t, disk_a, disk_s) == _arg_msg_sig(k, base_t, base_a, base_s):
            st, sa, ss = base_t, base_a, base_s
        else:
            st, sa, ss = van_t, van_a, van_s
        if k in st:
            prev_t[k] = st[k]
            if k in sa:
                prev_a.add(k)
                if k in ss:
                    prev_s[k] = copy.deepcopy(ss[k])
    return prev_t, prev_a, prev_s


def arg_msg_states_equal(
    t1: dict[str, str],
    a1: set[str],
    s1: dict[str, list[str | int]],
    t2: dict[str, str],
    a2: set[str],
    s2: dict[str, list[str | int]],
) -> bool:
    return all(_arg_msg_sig(k, t1, a1, s1) == _arg_msg_sig(k, t2, a2, s2) for k in (set(t1) | set(t2)))


def three_way_merge_arg_msgs(
    prev_t: dict[str, str],
    prev_a: set[str],
    prev_s: dict[str, list[str | int]],
    disk_t: dict[str, str],
    disk_a: set[str],
    disk_s: dict[str, list[str | int]],
    cur_t: dict[str, str],
    cur_a: set[str],
    cur_s: dict[str, list[str | int]],
    *,
    fname: str,
) -> tuple[dict[str, str], set[str], dict[str, list[str | int]]]:
    merged_t: dict[str, str] = {}
    merged_a: set[str] = set()
    merged_s: dict[str, list[str | int]] = {}
    conflicts: list[str] = []
    for k in sorted(set(prev_t) | set(disk_t) | set(cur_t)):
        bsig = _arg_msg_sig(k, prev_t, prev_a, prev_s)
        isig = _arg_msg_sig(k, disk_t, disk_a, disk_s)
        osig = _arg_msg_sig(k, cur_t, cur_a, cur_s)
        if osig == bsig:
            chosen = (disk_t, disk_a, disk_s) if isig is not None else None
        elif isig == bsig or isig == osig:
            chosen = (cur_t, cur_a, cur_s) if osig is not None else None
        else:
            conflicts.append(k)
            continue
        if chosen is not None:
            st, sa, ss = chosen
            merged_t[k] = st[k]
            if k in sa:
                merged_a.add(k)
                if k in ss:
                    merged_s[k] = copy.deepcopy(ss[k])
    if conflicts:
        raise ValueError(f"导出文本补丁冲突 ({fname}): {', '.join(conflicts[:5])}")
    return merged_t, merged_a, merged_s


def build_msbt_bytes_from_state(
    merged_state: dict[str, Any],
    base_doc: msbt.MsbtDocument,
) -> bytes:
    """Rebuild a Zstd-compressed `.msbt.zst` from a full state dict preserving raw blobs & arg segments."""
    doc = copy.deepcopy(base_doc)
    merged_texts = merged_state["texts"]
    raw_blobs = merged_state["raw_blobs"]
    arg_labels = merged_state["arg_labels"]
    arg_segments = merged_state["arg_segments"]
    for lbl in list(doc.labels):
        if lbl not in merged_texts:
            doc.remove_label(lbl)
    for lbl, txt in merged_texts.items():
        blob = raw_blobs.get(lbl)
        if blob is not None:
            if lbl in doc.labels and doc.txt_entries[doc.labels[lbl]] == blob:
                continue
            doc._set_blob(lbl, blob)
        elif lbl in arg_segments:
            doc.set_segments(lbl, arg_segments[lbl])
        else:
            doc.set_text(lbl, txt, encode_args=(lbl in arg_labels))
    return compress_msbt_doc(doc, level=19)


def stage_spine_portraits(
    portraits: dict[str, Path],
    romfs_root: Path,
) -> list[tuple[Path, bytes, str]]:
    """Validate & encode staged Spine portrait directories into `(dest_path, blob, rel_posix)` triples."""
    out: list[tuple[Path, bytes, str]] = []
    for face_id, src_dir in portraits.items():
        info = ma.validate_spine_portrait_dir(src_dir, expected_face_id=face_id)
        for kind, src_p in info["files"].items():
            raw = src_p.read_bytes()
            if kind == "spdb":
                rel = f"UI/Face/{face_id}/{face_id}.spdb"
                blob = raw
            else:
                rel = f"UI/Face/{face_id}/{face_id}.{kind}.zst"
                blob = raw if src_p.name.endswith(".zst") else compress_msbt_bytes(raw, level=12)
            out.append((romfs_root / rel, blob, rel))
    return out


def list_project_assets(project_dir: Path) -> list[str]:
    assets_root = project_dir / "assets" / "romfs"
    if not assets_root.is_dir():
        return []
    return sorted(
        src.relative_to(assets_root).as_posix()
        for src in assets_root.rglob("*")
        if src.is_file() and not mp.is_macos_metadata(src.name)
    )


def plan_three_way_bin_patch(
    project_dir: Path,
    rel: str,
    van_bf: gb.BinFile,
    base_bf: gb.BinFile,
    cur_bf: gb.BinFile,
    prev_snap_bf: gb.BinFile | None,
    *,
    validate_growth: bool = True,
) -> dict[str, Any] | None:
    """Compute incremental 3-way merged `.bin.patch.json` action (`write`, `unlink`, or `None` if unchanged)."""
    dest = project_dir / "patches" / "gamedata" / f"{rel}.patch.json"
    disk_raw = dest.read_bytes() if dest.is_file() else None
    disk_bf: gb.BinFile | None = None
    if disk_raw is not None:
        disk_patch = json.loads(disk_raw.decode("utf-8"))
        disk_bf = mp.apply_bin_patch(van_bf, disk_patch)

    if prev_snap_bf is not None:
        prev_bf = prev_snap_bf
    elif disk_bf is not None:
        prev_bf = ma.reconcile_first_export_bin_baseline(van_bf, disk_bf, base_bf)
    else:
        prev_bf = van_bf

    if not gb.diff_bins(prev_bf, cur_bf).get("tables"):
        return None

    if disk_bf is not None:
        merged_bytes, m_info = ma.merge_bin_three_way(prev_bf, disk_bf, cur_bf)
        if m_info.get("conflicts"):
            raise ValueError(f"导出补丁冲突 ({rel}): {m_info['conflicts'][:3]}")
        merged_bf = gb.read_bin(merged_bytes)
    else:
        merged_bf = cur_bf

    if validate_growth:
        g_dups = ma.validate_growth_list_categories(merged_bf)
        if g_dups:
            desc = "；".join(f"{d['group']} ({d['row']} x{d['count']})" for d in g_dups[:5])
            raise ValueError(f"导出成长表校验失败 ({rel})，分组存在重复类别: {desc}")

    final_patch = mp.build_bin_patch(van_bf, merged_bf)
    if final_patch.get("tables"):
        return {
            "action": "write",
            "dest": dest,
            "disk_raw": disk_raw,
            "merged_bf": merged_bf,
            "patch_bytes": json.dumps(final_patch, ensure_ascii=False, indent=2).encode("utf-8"),
        }
    return {
        "action": "unlink" if disk_raw is not None else "noop",
        "dest": dest,
        "disk_raw": disk_raw,
        "merged_bf": merged_bf,
        "patch_bytes": None,
    }


def build_updated_manifest(
    existing: dict[str, Any],
    *,
    name: str | None,
    default_name: str,
    gd_patches: list[str],
    msg_patches: list[str],
    asset_files: list[str] | None = None,
    sort_patches: bool = True,
) -> dict[str, Any]:
    manifest = dict(existing)
    manifest["schema"] = existing.get("schema", 1)
    manifest["name"] = name if name is not None else existing.get("name", default_name)
    manifest["gamedata_patches"] = sorted(gd_patches) if sort_patches else list(gd_patches)
    manifest["terrain_patches"] = existing.get("terrain_patches", [])
    manifest["msg_patches"] = sorted(msg_patches) if sort_patches else list(msg_patches)
    if asset_files is not None:
        manifest["asset_files"] = list(asset_files)
        manifest["asset_files_count"] = len(asset_files)
    else:
        manifest.setdefault("asset_files_count", 0)
    return manifest


# ---------------------------------------------------------------------------
# Shared catalog & Mod-first fallback name lookup helpers
# ---------------------------------------------------------------------------

def load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def load_msg_texts_mod_first(
    filename: str,
    *roots: Path | None,
    preserve_args: bool = False,
) -> dict[str, str]:
    for root in roots:
        p = find_msg_file(root, filename)
        if p is not None:
            return msbt.load_doc(str(p)).get_texts(preserve_args=preserve_args)
    return {}


def resolve_bin_mod_first(filename: str, mod_gd: Path | None, van_gd: Path) -> Path | None:
    if mod_gd is not None and (mod_gd / filename).is_file():
        return mod_gd / filename
    van_p = van_gd / filename
    return van_p if van_p.is_file() else None


def load_fallback_skills_map(
    van_gd: Path,
    mod_gd: Path | None,
    *msg_roots: Path | None,
) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    smsgs = load_msg_texts_mod_first("Skill.msbt.zst", *msg_roots, preserve_args=False)
    for fn in ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"):
        sp = resolve_bin_mod_first(fn, mod_gd, van_gd)
        if sp is None:
            continue
        tbl = gb.read_bin(sp).table("スキル")
        if tbl:
            for r in tbl.rows:
                if not r.key:
                    continue
                nm = smsgs.get(str(r.values.get("名前", "")), "") or r.key.removeprefix("SID_")
                hp = smsgs.get(str(r.values.get("ヘルプ", "")), "")
                out[r.key] = (nm, hp)
    return out


def load_fallback_items_map(
    van_gd: Path,
    mod_gd: Path | None,
    classify_fn: Any,
    *msg_roots: Path | None,
) -> dict[str, tuple[str, str, str, str]]:
    out: dict[str, tuple[str, str, str, str]] = {}
    imsgs = load_msg_texts_mod_first("Item.msbt.zst", *msg_roots, preserve_args=False)
    for fn in ("Item.bin", "Item_P0.bin", "Item_P1.bin"):
        ip = resolve_bin_mod_first(fn, mod_gd, van_gd)
        if ip is None:
            continue
        tbl = gb.read_bin(ip).table("アイテム")
        if tbl:
            for r in tbl.rows:
                if not r.key or r.key.startswith(">") or r.key == "IID_無し":
                    continue
                nm = imsgs.get(str(r.values.get("名前", "")), "") or r.key.removeprefix("IID_")
                hp = imsgs.get(str(r.values.get("ヘルプ", "")), "")
                fg, kl = classify_fn(r.key, int(r.values.get("種類", 15)), int(r.values.get("用途", 0)))
                out[r.key] = (nm, hp, fg, kl)
    return out


def load_fallback_persons_map(
    van_gd: Path,
    mod_gd: Path | None,
    *msg_roots: Path | None,
) -> dict[str, str]:
    out: dict[str, str] = {}
    pmsgs = load_msg_texts_mod_first("Person.msbt.zst", *msg_roots, preserve_args=False)
    pp = resolve_bin_mod_first("Person.bin", mod_gd, van_gd)
    if pp is not None:
        tbl = gb.read_bin(pp).table("個人")
        if tbl:
            for r in tbl.rows:
                if not r.key:
                    continue
                out[r.key] = pmsgs.get(str(r.values.get("名前", "")), "") or r.key.removeprefix("PID_")
    return out


def load_ride_details_catalog(catalog_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load `ride_details.json` indexed by ride RID (`RID_*`)."""
    p = catalog_path if catalog_path is not None else (Path(__file__).resolve().parent / "ride_details.json")
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for info in raw.values():
            if isinstance(info, dict) and info.get("key"):
                out[str(info["key"])] = info
    return out


def resolve_ride_name(
    rid: str,
    name_key: str = "",
    *,
    mod_ride_msgs: dict[str, str] | None = None,
    van_ride_msgs: dict[str, str] | None = None,
    ride_details_by_key: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Resolve localized ride name: Mod Ride.msbt -> Vanilla Ride.msbt -> local catalog -> raw RID."""
    if not rid:
        return ""
    if name_key:
        if mod_ride_msgs and mod_ride_msgs.get(name_key):
            return str(mod_ride_msgs[name_key])
        if van_ride_msgs and van_ride_msgs.get(name_key):
            return str(van_ride_msgs[name_key])
    if ride_details_by_key:
        rd = ride_details_by_key.get(rid)
        if rd and rd.get("name"):
            return str(rd["name"])
    return rid.removeprefix("RID_")


# ---------------------------------------------------------------------------
# Person Asset Rule & Effective FID Resolution (shared with mod_ref_index)
# ---------------------------------------------------------------------------

class _AssetRowLike(Protocol):
    key: str
    values: dict[str, Any]


_RowT = TypeVar("_RowT", bound=_AssetRowLike)


def pick_primary_asset_rule(
    tokens: set[str],
    idx_rules: list[tuple[int, _RowT]],
    direct_tokens: set[str] | None = None,
    pid: str = "",
) -> _RowT | None:
    if not idx_rules:
        return None
    avoid_tokens = {"3部", "SID_冥界兵", "AID_方尖塔", "Spine", "ダンジョン", "デモ", "!デフォルト衣装"}

    def _score(idx_row: tuple[int, _RowT]) -> tuple[int, int, int, int, int, int, int, int]:
        idx, r = idx_row
        conds = r.values.get("条件") or []
        matching_clauses = [cl for cl in conds if any(tok in tokens for tok in cl)]
        exact_base = any(cl and all(tok in tokens for tok in cl) for cl in matching_clauses)
        exclusive = bool(conds) and len(matching_clauses) == len(conds)
        own_pid_all_pen = 0 if (pid and conds and all(pid in cl for cl in conds)) else 1
        direct_pen = 0 if (direct_tokens is None or any(any(tok in direct_tokens for tok in cl) for cl in matching_clauses)) else 1
        has_app = bool(r.values.get("容姿"))
        has_head = bool(r.values.get("頭モデル"))
        has_hair = bool(r.values.get("髪モデル"))
        has_body = bool(r.values.get("体モデル"))
        has_visual = has_app or has_head or has_hair or has_body

        best_clause_pen = 999
        min_clause_len = 99
        for cl in matching_clauses:
            pen = 0
            if any(t.startswith("JID_") for t in cl):
                pen += 50
            if any(t in avoid_tokens for t in cl):
                pen += 20
            if any(t.startswith("!") for t in cl):
                pen += 5
            if pen < best_clause_pen or (pen == best_clause_pen and len(cl) < min_clause_len):
                best_clause_pen = pen
                min_clause_len = len(cl)

        if exact_base and has_visual:
            tier = 0
        elif has_app and best_clause_pen < 20:
            tier = 1
        elif has_head and best_clause_pen < 20:
            tier = 2
        elif has_app:
            tier = 3
        elif has_visual and best_clause_pen < 50:
            tier = 4
        elif has_visual:
            tier = 5
        else:
            tier = 6
        richness = -(int(has_app) * 4 + int(has_head) * 2 + int(has_hair) + int(has_body))
        shared_pen = 0 if exclusive else 1
        return (tier, own_pid_all_pen, direct_pen, shared_pen, best_clause_pen, min_clause_len, richness, idx)

    return min(idx_rules, key=_score)[1]


def resolve_person_fids(
    persons: Iterable[_AssetRowLike],
    rules: Iterable[_AssetRowLike],
    appearances: Iterable[_AssetRowLike],
) -> dict[str, str]:
    """Resolve effective appearance bindings without creating a session."""
    # 1. Index AssetTable rules by every condition token once: O(R)
    tok_to_rules: dict[str, list[tuple[int, _AssetRowLike]]] = {}
    for idx, r in enumerate(rules):
        seen_toks: set[str] = set()
        for cl in (r.values.get("条件") or []):
            for tok in cl:
                if tok and tok not in seen_toks:
                    seen_toks.add(tok)
                    tok_to_rules.setdefault(tok, []).append((idx, r))

    # 2. Index appearance table keys once: O(A)
    app_keys: dict[str, str] = {}
    for ar in appearances:
        if ar.key:
            app_keys[ar.key] = ar.key
            if ar.key.startswith("FID_"):
                app_keys[ar.key.removeprefix("FID_")] = ar.key

    # 3. Pre-index Person.bin rows by PID for O(1) アセット流用 traversal
    person_by_pid = {r.key: r for r in persons if r.key}

    fid_map: dict[str, str] = {}
    eff_tok_fid_cache: dict[tuple[frozenset[str], frozenset[str], str], str] = {}
    for pid in person_by_pid:
        prow0 = person_by_pid[pid]
        direct_tokens: set[str] = {pid}
        raw_flags0 = str(prow0.values.get("アセットフラグ", ""))
        if raw_flags0:
            for part in raw_flags0.split(","):
                p = part.strip()
                if p:
                    direct_tokens.add(p)

        tokens: set[str] = set(direct_tokens)
        seen_p: set[str] = {pid}
        cur = str(prow0.values.get("アセット流用", ""))
        while cur and cur not in seen_p:
            seen_p.add(cur)
            tokens.add(cur)
            prow = person_by_pid.get(cur)
            if prow is None:
                break
            raw_flags = str(prow.values.get("アセットフラグ", ""))
            if raw_flags:
                for part in raw_flags.split(","):
                    p = part.strip()
                    if p:
                        tokens.add(p)
            cur = str(prow.values.get("アセット流用", ""))

        eff_all = frozenset(t for t in tokens if t in tok_to_rules)
        if not eff_all:
            continue
        eff_direct = frozenset(t for t in direct_tokens if t in tok_to_rules)
        eff_pid = pid if pid in tok_to_rules else ""
        ck = (eff_all, eff_direct, eff_pid)
        cached_fid = eff_tok_fid_cache.get(ck)
        if cached_fid is None:
            cand_by_idx: dict[int, _AssetRowLike] = {}
            for tok in eff_all:
                for idx, r in tok_to_rules[tok]:
                    cand_by_idx[idx] = r
            rule = pick_primary_asset_rule(
                set(eff_all),
                sorted(cand_by_idx.items()),
                direct_tokens=set(eff_direct),
                pid=eff_pid,
            )
            app_ref = str(rule.values.get("容姿", "")).strip() if rule is not None else ""
            cached_fid = (
                app_keys.get(app_ref) or (app_ref if app_ref.startswith("FID_") else f"FID_{app_ref}")
                if app_ref
                else ""
            )
            eff_tok_fid_cache[ck] = cached_fid
        if cached_fid:
            fid_map[pid] = cached_fid

    return fid_map
