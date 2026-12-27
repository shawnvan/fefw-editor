"""mod_merge_inputs.py - Layer 1 input validation, vanilla probing, name resolution, and drift checks.

Depends only on stdlib, leaf/core modules, `mod_merge_models`, and `mod_merge_diagnostics`.
Uses module-attribute calls (`os.walk`, `gb.read_bin`, etc.) for monkeypatch safety.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Callable

import gamedata_bin as gb
import mod_global_save as mgs
import mod_merge_diagnostics as mmpf
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_terrain as mmt
import mod_project as mp
import mod_session_base as msb
import msbt
from mod_merge_models import (
    FaceBaselineRecord,
    FileDigest,
    HERE,
    MergeInputError,
    MergePlan,
    _FIELD_ZH_LABELS,
    _G0_MARKER_FILES,
    _PATCH_PROJECT_MARKERS,
    _is_dispos_bin,
)

class MergeNameResolver:
    """Resolve Chinese display names for IDs and fields while always retaining raw IDs."""

    def __init__(self, vanilla_root: Path, vanilla_gd: Path) -> None:
        self.vanilla_root = vanilla_root
        self.vanilla_gd = vanilla_gd
        self._id_to_zh: dict[str, str] = {}
        self._msg_texts: dict[str, str] = {}
        self._terrain_msgs: dict[str, str] = {}
        self._terrain_id_to_zh: dict[str, str] = {}
        self._fid_to_zh: dict[str, str | None] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._load_msbt_catalog()
        self._load_chinese_names_json()
        self._load_ride_details_json()
        self._load_bin_name_links()

    def _load_msbt_catalog(self) -> None:
        msg_dir = mp._find_vanilla_msg_dir(self.vanilla_root, "CNzh")
        if msg_dir is None:
            msg_dir = mp._find_vanilla_msg_dir(HERE, "CNzh")
        if msg_dir is None or not msg_dir.is_dir():
            return
        for fname in (
            "Job.msbt.zst",
            "Person.msbt.zst",
            "Item.msbt.zst",
            "Skill.msbt.zst",
            "Legion.msbt.zst",
            "BattleTitle.msbt.zst",
            "Terrain.msbt.zst",
        ):
            p = msg_dir / fname
            if not p.is_file():
                continue
            try:
                texts = msbt.read(str(p))
            except Exception:
                continue
            for k, v in texts.items():
                if not v:
                    continue
                clean = str(v).replace("\n", " ").strip()
                if not clean:
                    continue
                self._msg_texts.setdefault(k, clean)
                if fname == "Terrain.msbt.zst":
                    self._terrain_msgs.setdefault(k, clean)
                # Direct prefix mapping: MJID_X -> JID_X, MPID_X -> PID_X, etc.
                for m_pref, id_pref in (
                    ("MJID_", "JID_"),
                    ("MPID_", "PID_"),
                    ("MIID_", "IID_"),
                    ("MSID_", "SID_"),
                    ("MRID_", "RID_"),
                    ("MLID_", "LID_"),
                ):
                    if k.startswith(m_pref):
                        self._id_to_zh.setdefault(id_pref + k[len(m_pref):], clean)

    def _load_chinese_names_json(self) -> None:
        for base in (self.vanilla_root, HERE):
            cn_path = base / "chinese_names.json"
            if not cn_path.is_file():
                continue
            try:
                data = json.loads(cn_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            for section in data.values():
                if not isinstance(section, dict):
                    continue
                for k, v in section.items():
                    if isinstance(k, str) and isinstance(v, str) and v.strip():
                        self._id_to_zh.setdefault(k, v.strip())
            break

    def _load_ride_details_json(self) -> None:
        for base in (self.vanilla_root, HERE):
            rp = base / "ride_details.json"
            if not rp.is_file():
                continue
            try:
                cat = msb.load_ride_details_catalog(rp)
            except Exception:
                continue
            for k, info in cat.items():
                zh = str(info.get("zh") or info.get("name") or "").strip()
                if zh:
                    self._id_to_zh.setdefault(k, zh)
            break

    def _load_bin_name_links(self) -> None:
        specs = (
            ("Job.bin", "兵種"),
            ("Job.bin", "乗り物"),
            ("Person.bin", "個人"),
            ("Item.bin", "アイテム"),
            ("Skill.bin", "スキル"),
            ("Legion.bin", "軍団兵"),
            ("Terrain.bin", "地形属性"),
        )
        cache: dict[str, gb.BinFile | None] = {}
        van_index = _VanillaPathIndex(self.vanilla_root, self.vanilla_gd)
        for fname, tname in specs:
            if fname not in cache:
                p = find_vanilla_file(self.vanilla_root, self.vanilla_gd, f"GameData/{fname}", van_index=van_index)
                if p is not None and p.is_file():
                    try:
                        cache[fname] = gb.read_bin(p)
                    except Exception:
                        cache[fname] = None
                else:
                    cache[fname] = None
            bf = cache[fname]
            if bf is None:
                continue
            tbl = bf.table(tname)
            if tbl is None:
                continue
            for r in tbl.rows:
                if not r.key:
                    continue
                nkey = str(r.values.get("名前", "") or "")
                if fname == "Terrain.bin" and tname == "地形属性":
                    if nkey:
                        tzh = self._terrain_msgs.get(nkey) or self._msg_texts.get(nkey)
                        if tzh:
                            self._terrain_id_to_zh[r.key] = tzh
                            self._id_to_zh.setdefault(r.key, tzh)
                    continue
                if r.key in self._id_to_zh:
                    continue
                if nkey and nkey in self._msg_texts:
                    self._id_to_zh[r.key] = self._msg_texts[nkey]

        # Build conservative FID -> unique Chinese character name lookup from Person.bin + AssetTable.bin
        person_bf = cache.get("Person.bin")
        asset_p = find_vanilla_file(self.vanilla_root, self.vanilla_gd, "GameData/AssetTable.bin", van_index=van_index)
        asset_bf: gb.BinFile | None = None
        if asset_p is not None and asset_p.is_file():
            try:
                asset_bf = gb.read_bin(asset_p)
            except Exception:
                asset_bf = None

        fid_zh_sets: dict[str, set[str]] = {}
        if person_bf is not None and asset_bf is not None:
            p_tbl = person_bf.table("個人")
            at_rules = asset_bf.table("アセットテーブル")
            at_app = asset_bf.table("容姿情報")
            if p_tbl is not None and at_rules is not None and at_app is not None:
                app_keys: dict[str, str] = {}
                for ar in at_app.rows:
                    if ar.key:
                        app_keys[ar.key] = ar.key
                        if ar.key.startswith("FID_"):
                            app_keys[ar.key[4:]] = ar.key
                tok_to_fids: dict[str, set[str]] = {}
                for rr in at_rules.rows:
                    app_ref = str(rr.values.get("容姿", "") or "").strip()
                    if not app_ref:
                        continue
                    fid_norm = app_keys.get(app_ref)
                    if not fid_norm:
                        continue
                    for cl in (rr.values.get("条件") or []):
                        for tok in cl:
                            if tok:
                                tok_to_fids.setdefault(tok, set()).add(fid_norm)
                for pr in p_tbl.rows:
                    if not pr.key:
                        continue
                    zh = self._id_to_zh.get(pr.key)
                    if not zh:
                        continue
                    tokens: set[str] = {pr.key}
                    raw_flags = str(pr.values.get("アセットフラグ", "") or "")
                    for part in raw_flags.split(","):
                        pt = part.strip()
                        if pt:
                            tokens.add(pt)
                    matched_fids: set[str] = set()
                    for tok in tokens:
                        matched_fids.update(tok_to_fids.get(tok, ()))
                    for fid_norm in matched_fids:
                        fid_zh_sets.setdefault(fid_norm, set()).add(zh)

        for fid_norm, zhs in fid_zh_sets.items():
            if len(zhs) == 1:
                self._fid_to_zh[fid_norm] = next(iter(zhs))
            else:
                # Multiple distinct character names share this FID: mark ambiguous -> show raw FID
                self._fid_to_zh[fid_norm] = None

    def resolve_face_fid_zh(self, raw_fid: str) -> str | None:
        """Resolve an unambiguous Chinese character name for a `FID_*` texture name, or None."""
        if not raw_fid:
            return None
        self._ensure_loaded()
        if raw_fid in self._fid_to_zh:
            return self._fid_to_zh[raw_fid]
        if raw_fid.startswith("FID_"):
            pid_guess = "PID_" + raw_fid[4:]
            zh = self._id_to_zh.get(pid_guess)
            if zh:
                return zh
        return None

    def resolve_terrain_zh(self, raw_tid: str) -> str | None:
        """Resolve Chinese terrain name strictly via vanilla Terrain.bin -> CNzh/Terrain.msbt.zst."""
        if not raw_tid:
            return None
        self._ensure_loaded()
        return self._terrain_id_to_zh.get(raw_tid)

    def resolve_id_zh(self, raw_id: str) -> str | None:
        if not raw_id:
            return None
        self._ensure_loaded()
        zh = self._id_to_zh.get(raw_id)
        if zh:
            return zh
        if raw_id.startswith("RID_"):
            # Reliance RID often maps to PID_<stem>
            pid_guess = "PID_" + raw_id[4:]
            zh = self._id_to_zh.get(pid_guess)
            if zh:
                return zh
        return self._msg_texts.get(raw_id)

    def format_object(self, raw_key: str) -> str:
        if not raw_key:
            return ""
        # Handle Reliance pair "RID_A <-> RID_B"
        if " <-> " in raw_key:
            left, right = raw_key.split(" <-> ", 1)
            return f"{self.format_object(left)} <-> {self.format_object(right)}"
        zh = self.resolve_id_zh(raw_key)
        if zh and zh != raw_key:
            return f"{zh} ({raw_key})"
        return raw_key

    def format_field(self, field_name: str) -> str:
        if not field_name:
            return ""
        base_name = field_name
        suffix = ""
        if "#" in field_name:
            base_name, num = field_name.split("#", 1)
            suffix = f"#{num}"
        zh = _FIELD_ZH_LABELS.get(field_name) or _FIELD_ZH_LABELS.get(base_name)
        if zh:
            label = f"{zh}{suffix}" if suffix and field_name not in _FIELD_ZH_LABELS else zh
            if label != field_name:
                return f"{label} ({field_name})"
        return field_name


# ---------------------------------------------------------------------------
# Input Resolution, Validation & Fingerprinting
# ---------------------------------------------------------------------------

def _paths_overlap(a: Path, b: Path) -> bool:
    """Return True if paths `a` and `b` are identical or ancestor/descendant (symlink-aware)."""
    if msb.is_same_or_within_fs(a, b) or msb.is_same_or_within_fs(b, a):
        return True
    try:
        ra = a.resolve()
        rb = b.resolve()
        if ra == rb or rb in ra.parents or ra in rb.parents:
            return True
    except OSError:
        pass
    return False


def _detect_patch_project(raw_dir: Path, resolved_root: Path) -> str | None:
    """Return a human-readable reason if directory looks like a Mod patch project."""
    check_dirs: list[Path] = []
    for d in (raw_dir, resolved_root):
        if d not in check_dirs:
            check_dirs.append(d)
    for d in check_dirs:
        if not d.is_dir():
            continue
        for marker in _PATCH_PROJECT_MARKERS:
            if (d / marker).is_file():
                return f"检测到补丁工程清单 {marker} ({d / marker})"
        patches_dir = d / "patches"
        if patches_dir.is_dir():
            for sub in ("gamedata", "msg", "terrains"):
                if (patches_dir / sub).is_dir():
                    return f"检测到补丁工程目录 patches/{sub} ({patches_dir / sub})"
            if any(patches_dir.rglob("*.patch.json")):
                return f"检测到补丁工程文件 *.patch.json ({patches_dir})"
    return None


def _detect_g0_in_mod(raw_dir: Path, resolved_root: Path) -> str | None:
    """Return a human-readable reason if directory belongs to a G0 incremental Mod."""
    probes: list[Path | None] = [
        raw_dir,
        resolved_root,
        resolved_root / "GameData",
    ]
    if resolved_root.name.lower() == "g0-data":
        probes.append(resolved_root.parent)
    state, _pack_root, detail = msb.classify_g0_dir(*probes)
    if state != "none":
        return detail or f"检测到 G0 增量 Mod 结构（{raw_dir}）"
    if msb.detect_g0_pack_root_loose(resolved_root) is not None:
        return f"检测到 G0 增量 Mod 数据根目录（{resolved_root}）"
    if msb.detect_g0_pack_root_loose(raw_dir) is not None:
        return f"检测到 G0 增量 Mod 目录（{raw_dir}）"
    for d in (raw_dir, resolved_root):
        if not d.is_dir():
            continue
        for child in d.iterdir():
            low = child.name.lower()
            if child.is_dir() and low == "g0-data":
                return f"检测到 g0-data 目录（{child}）"
            if child.is_file() and (low in _G0_MARKER_FILES or low.endswith(".plan")):
                return f"检测到 G0 标记文件 {child.name}（{child}）"
        gd = mp._find_child_dir_ci(d, "GameData")
        if gd is not None and any(gd.rglob("*.plan")):
            return f"检测到 G0 .plan 增量文件（{gd}）"
    return None


def resolve_and_validate_vanilla(vanilla: Path) -> tuple[Path, Path]:
    """Resolve and validate vanilla baseline directory into `(van_base, van_gd)`."""
    vpath = Path(vanilla)
    if not vpath.exists() or not vpath.is_dir():
        raise MergeInputError(f"原版基线目录不存在或不是目录：{vpath}")
    van_gd = mp._find_vanilla_gamedata(vpath)
    if not van_gd.is_dir():
        raise MergeInputError(f"原版基线目录中找不到 GameData：{vpath}")
    if not any(p.is_file() for p in van_gd.rglob("*.bin")):
        raise MergeInputError(f"原版基线 GameData 目录中未找到 .bin 数据文件：{van_gd}")
    van_base = van_gd.parent if van_gd.name.lower() == "gamedata" else vpath
    return van_base, van_gd


def resolve_and_validate_mod_input(
    raw_path: Path,
    label: str,
    van_base: Path,
    van_gd: Path,
) -> Path:
    """Resolve a single plain RomFS Mod input to its data root, rejecting G0/patch/incompatible dirs."""
    p = Path(raw_path)
    if not p.exists():
        raise MergeInputError(f"{label} 目录不存在：{p}")
    if not p.is_dir():
        raise MergeInputError(f"{label} 不是目录：{p}")

    resolved = mp.resolve_mod_data_root(p)

    g0_reason = _detect_g0_in_mod(p, resolved)
    if g0_reason:
        raise MergeInputError(
            f"{label} 是 G0 增量 Mod，首版「Mod 合并」仅支持普通 RomFS Mod：{g0_reason}"
        )

    patch_reason = _detect_patch_project(p, resolved)
    if patch_reason:
        raise MergeInputError(
            f"{label} 是补丁工程目录，首版「Mod 合并」仅支持普通 RomFS Mod：{patch_reason}"
        )

    # Reject multi-mod pack containers when resolve_mod_data_root could not pick a single mod
    mods_sub = mp._find_child_dir_ci(p, "mods")
    if (
        mods_sub is not None
        and resolved == p
        and mp._find_child_dir_ci(p, "GameData") is None
        and mp._find_child_dir_ci(p, "Msg") is None
        and mp._find_child_dir_ci(p, "Layout") is None
        and mp._find_child_dir_ci(p, "UI") is None
    ):
        raise MergeInputError(
            f"{label} 似乎是多 Mod 合集目录（包含 mods/ 子目录），请选择具体的单个普通 RomFS Mod 目录：{p}"
        )

    # Reject exefs-only Switch patch dirs
    if (
        mp._find_child_dir_ci(p, "exefs") is not None
        and mp._find_child_dir_ci(p, "romfs") is None
        and mp._find_child_dir_ci(resolved, "GameData") is None
        and mp._find_child_dir_ci(resolved, "Msg") is None
        and mp._find_child_dir_ci(resolved, "Layout") is None
        and mp._find_child_dir_ci(resolved, "UI") is None
    ):
        raise MergeInputError(
            f"{label} 仅包含 exefs 代码补丁，缺少普通 RomFS 结构：{p}"
        )

    # Reject double-nested romfs/romfs
    nested_romfs = mp._find_child_dir_ci(resolved, "romfs")
    if nested_romfs is not None:
        raise MergeInputError(
            f"{label} 存在异常嵌套的 romfs/romfs 目录结构，请检查输入目录：{resolved}"
        )

    # Reject selecting vanilla baseline itself as a source Mod
    if msb.same_fs_entry(resolved, van_base) or msb.same_fs_entry(resolved, van_gd):
        raise MergeInputError(f"{label} 不能直接指向当前原版基线目录：{p}")

    return resolved


class _VanillaPathIndex:
    """Case-insensitive canonical path index over the vanilla baseline."""

    def __init__(self, van_base: Path, van_gd: Path) -> None:
        self.van_base = van_base
        self.van_gd = van_gd
        self._by_low: dict[str, list[tuple[str, Path]]] = {}
        self._seen_exact: set[str] = set()
        self._walk_errors: list[tuple[str, str]] = []
        self._symlink_dirs: list[tuple[str, str]] = []
        self._symlink_files: list[tuple[str, str]] = []
        self._build()

    def _register(self, rel_posix: str, path: Path) -> None:
        if rel_posix in self._seen_exact:
            return
        self._seen_exact.add(rel_posix)
        self._by_low.setdefault(rel_posix.lower(), []).append((rel_posix, path))

    def _walk_dir(self, root: Path, prefix: str) -> None:
        if root.is_symlink():
            lbl = prefix or root.name
            self._symlink_dirs.append((lbl, f"原版目录为符号链接：{lbl}（无法安全遍历）"))
            return
        if not root.exists() or not root.is_dir():
            return

        def _on_walk_error(exc: OSError) -> None:
            bad_p = Path(exc.filename) if exc.filename else root
            try:
                sub = bad_p.relative_to(root).as_posix()
                rel = f"{prefix}/{sub}" if (prefix and sub != ".") else (prefix or sub)
            except ValueError:
                rel = f"{prefix}/{bad_p.name}" if prefix else str(bad_p)
            self._walk_errors.append((rel, f"无法遍历原版目录 {rel}：{exc}"))

        for dirpath, dirnames, filenames in os.walk(
            root, topdown=True, followlinks=False, onerror=_on_walk_error
        ):
            cur_dir = Path(dirpath)
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if mp.is_macos_metadata(dname):
                    continue
                dpath = cur_dir / dname
                sub_rel = dpath.relative_to(root).as_posix()
                rel_posix = f"{prefix}/{sub_rel}" if prefix else sub_rel
                if dpath.is_symlink():
                    self._symlink_dirs.append(
                        (rel_posix, f"原版目录包含符号链接：{rel_posix}（无法安全遍历）")
                    )
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                if mp.is_macos_metadata(fname):
                    continue
                fpath = cur_dir / fname
                if fpath.is_symlink():
                    sub_rel = fpath.relative_to(root).as_posix()
                    rel_posix = f"{prefix}/{sub_rel}" if prefix else sub_rel
                    self._symlink_files.append(
                        (rel_posix, f"原版文件为符号链接：{rel_posix}（无法安全核验）")
                    )
                    continue
                if not fpath.is_file():
                    continue
                sub_rel = fpath.relative_to(root).as_posix()
                rel_posix = f"{prefix}/{sub_rel}" if prefix else sub_rel
                self._register(rel_posix, fpath)

    def _build(self) -> None:
        self._walk_dir(self.van_gd, "GameData")
        for sub in ("Msg", "Layout", "UI"):
            for cand in (self.van_base / "romfs" / sub, self.van_base / sub):
                self._walk_dir(cand, sub)
        for lang in ("CNzh", "JPja"):
            self._walk_dir(self.van_base / lang, f"Msg/{lang}")

    def resolve(self, rel_posix: str) -> tuple[str | None, Path | None, str | None]:
        """Return `(canonical_rel, vanilla_path, ambiguity_error)` for `rel_posix`."""
        matches = self._by_low.get(rel_posix.lower())
        if not matches:
            return None, None, None
        if len(matches) == 1:
            return matches[0][0], matches[0][1], None
        for canon, path in matches:
            if canon == rel_posix:
                return canon, path, None
        return (
            None,
            None,
            f"路径 {rel_posix!r} 在原版基线中匹配到多个仅大小写不同的文件，无法确定唯一规范路径",
        )

    def iter_matching(self, predicate: Callable[[str], bool]) -> list[tuple[str, Path]]:
        """Return sorted `(canonical_rel, disk_path)` pairs matching `predicate` across the vanilla index."""
        out: list[tuple[str, Path]] = []
        for entries in self._by_low.values():
            for canon, path in entries:
                if predicate(canon):
                    out.append((canon, path))
        out.sort(key=lambda kv: kv[0])
        return out

    def terrain_scan_issues(self) -> list[str]:
        """Return directory-walk or symlink errors affecting `GameData` or `GameData/Terrains`."""
        issues: list[str] = []
        for rel, msg in self._walk_errors + self._symlink_dirs + self._symlink_files:
            low = rel.lower().rstrip("/")
            if low == "gamedata" or low == "gamedata/terrains" or low.startswith("gamedata/terrains/"):
                if msg not in issues:
                    issues.append(msg)
        return issues

    def dispos_scan_issues(self) -> list[str]:
        """Return directory-walk or symlink errors affecting `GameData` or `GameData/Dispos`."""
        issues: list[str] = []
        for rel, msg in self._walk_errors + self._symlink_dirs + self._symlink_files:
            low = rel.lower().rstrip("/")
            if low == "gamedata" or low == "gamedata/dispos" or low.startswith("gamedata/dispos/"):
                if msg not in issues:
                    issues.append(msg)
        return issues


def _normalize_new_romfs_rel(rel_posix: str) -> str:
    """Normalize standard top-level RomFS folder casing for brand-new (non-vanilla) files."""
    if mmf.is_face_arc_rel_path(rel_posix):
        return mmf.canonical_face_arc_rel(rel_posix)
    if mmi.is_icon_arc_rel_path(rel_posix):
        return mmi.canonical_icon_arc_rel(rel_posix)
    parts = list(Path(rel_posix).parts)
    if not parts:
        return rel_posix
    top_map = {
        "gamedata": "GameData",
        "msg": "Msg",
        "layout": "Layout",
        "ui": "UI",
    }
    p0_low = parts[0].lower()
    if p0_low in top_map:
        parts[0] = top_map[p0_low]
    if len(parts) >= 2 and parts[0] == "GameData":
        sub_map = {
            "dispos": "Dispos",
            "hubdispos": "HubDispos",
            "terrains": "Terrains",
            "combat": "Combat",
            "gmap": "Gmap",
            "mapdrawer": "MapDrawer",
        }
        p1_low = parts[1].lower()
        if p1_low in sub_map:
            parts[1] = sub_map[p1_low]
    elif len(parts) >= 2 and parts[0] == "Msg":
        lang_map = {
            "cnzh": "CNzh",
            "jpja": "JPja",
            "twzh": "TWzh",
            "euen": "EUen",
            "usen": "USen",
            "krko": "KRko",
        }
        p1_low = parts[1].lower()
        if p1_low in lang_map:
            parts[1] = lang_map[p1_low]
    elif len(parts) >= 2 and parts[0] == "Layout":
        if parts[1].lower() == "textures":
            parts[1] = "Textures"
    elif len(parts) >= 2 and parts[0] == "UI":
        if parts[1].lower() == "face":
            parts[1] = "Face"
    return Path(*parts).as_posix()


def _same_optional_root(a: Path | None, b: Path | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if msb.same_fs_entry(a, b):
        return True
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def _find_face_candidates_in_root(
    root: Path,
    canon_rel: str,
    tier_label: str,
) -> tuple[list[Path], list[str]]:
    """Case-insensitively find `Layout/Textures/Face*.arc.zst` under `root` without following symlinks."""
    errors: list[str] = []
    if root.is_symlink():
        errors.append(f"{tier_label} 目录为符号链接，无法安全读取头像基线：{root}")
        return [], errors
    if not root.exists() or not root.is_dir():
        return [], errors

    target_parts = Path(canon_rel).parts  # ("Layout", "Textures", "Face*.arc.zst")
    cur_dirs: list[Path] = [root]
    for seg_idx, seg in enumerate(target_parts):
        seg_low = seg.lower()
        is_last = seg_idx == len(target_parts) - 1
        next_items: list[Path] = []
        for parent in cur_dirs:
            try:
                children = sorted(parent.iterdir(), key=lambda p: p.name)
            except OSError as exc:
                errors.append(f"无法读取 {tier_label} 目录 {parent}：{exc}")
                continue
            for child in children:
                if mp.is_macos_metadata(child.name):
                    continue
                if child.name.lower() != seg_low:
                    continue
                if child.is_symlink():
                    errors.append(f"{tier_label} 中的头像基线路径包含符号链接：{child}")
                    continue
                if is_last:
                    if child.is_file():
                        next_items.append(child)
                else:
                    if child.is_dir():
                        next_items.append(child)
        cur_dirs = next_items
        if not cur_dirs:
            break
    return cur_dirs, errors


def _dedup_fs_paths(paths: list[Path]) -> list[Path]:
    unique: list[Path] = []
    for cand in paths:
        if any(msb.same_fs_entry(cand, prev) for prev in unique):
            continue
        unique.append(cand)
    return unique


def _path_mixes_with_mod(cand: Path, mod_root: Path) -> bool:
    if msb.same_fs_entry(cand, mod_root) or msb.is_same_or_within_fs(cand, mod_root):
        return True
    try:
        rc = cand.resolve()
        rm = mod_root.resolve()
        if rc == rm or rm in rc.parents:
            return True
    except OSError:
        pass
    return False


def _vanilla_face_candidate_roots(
    van_base: Path,
    van_gd: Path,
    vanilla_raw: Path | None = None,
) -> list[Path]:
    """Return deduplicated vanilla baseline root candidates for Face pack lookup and export protection."""
    v_cands: list[Path] = []
    if vanilla_raw is not None:
        vr = Path(vanilla_raw)
        vr_sub = vr / "romfs"
        if vr_sub.exists() or vr_sub.is_symlink():
            v_cands.append(vr_sub)
        v_cands.append(vr)
    v_sub = van_base / "romfs"
    if v_sub.exists() or v_sub.is_symlink():
        v_cands.append(v_sub)
    v_cands.append(van_base)
    if van_gd.parent != van_base:
        v_cands.append(van_gd.parent)
    return _dedup_fs_paths(v_cands)


def resolve_face_baseline_pack(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
    *,
    vanilla_raw: Path | None = None,
    mod_a_root: Path | None = None,
    mod_b_root: Path | None = None,
    mod_a_disk_path: Path | None = None,
    mod_b_disk_path: Path | None = None,
    canonical_fn: Callable[[str], str] = mmf.canonical_face_arc_rel,
    domain_label: str = "头像",
) -> FaceBaselineRecord:
    """Resolve the single authoritative read-only baseline archive for one Face/Icon pack.

    Priority (independent per pack):
      1. Explicit read-only `romfs_root` (accepts `romfs` itself or outer directory containing `romfs/`).
      2. Selected vanilla baseline (`vanilla_raw`, `vanilla_raw/romfs`, `van_base/romfs`, `van_base`, `van_gd.parent`).
    Never falls back to working directory (`HERE`), active Mod, or another pack.
    """
    canon_rel = canonical_fn(rel_posix)

    def _check_mod_mixing(p: Path, tier_lbl: str) -> str | None:
        for mlbl, mroot, mfile in (
            ("Mod A", mod_a_root, mod_a_disk_path),
            ("Mod B", mod_b_root, mod_b_disk_path),
        ):
            if mfile is not None and mfile.exists() and msb.same_fs_entry(p, mfile):
                return f"{tier_lbl} 选中的{domain_label}基线包与 {mlbl} 指向同一文件，禁止与源 Mod 混用：{p}"
            if mroot is not None and _path_mixes_with_mod(p, mroot):
                return f"{tier_lbl} 选中的{domain_label}基线包位于 {mlbl} 目录内，禁止与源 Mod 混用：{p}"
        return None

    tiers: list[tuple[str, str, list[Path]]] = []
    if romfs_root is not None:
        r_raw = Path(romfs_root)
        r_cands: list[Path] = [r_raw]
        r_sub = r_raw / "romfs"
        if r_sub.exists() or r_sub.is_symlink():
            r_cands.append(r_sub)
        tiers.append(("romfs", "外置只读 RomFS", _dedup_fs_paths(r_cands)))

    tiers.append(
        ("vanilla", "原版基线", _vanilla_face_candidate_roots(van_base, van_gd, vanilla_raw))
    )

    for tier_code, tier_lbl, tier_roots in tiers:
        found: list[Path] = []
        errs: list[str] = []
        for root in tier_roots:
            cands, root_errs = _find_face_candidates_in_root(root, canon_rel, tier_lbl)
            found.extend(cands)
            errs.extend(root_errs)
        if errs:
            return FaceBaselineRecord(
                rel_path=canon_rel,
                tier="error",
                source_label=tier_lbl,
                resolved_path=None,
                exists=False,
                error=errs[0],
            )
        unique_found = _dedup_fs_paths(found)
        if len(unique_found) > 1:
            paths_txt = " 与 ".join(str(p) for p in unique_found[:3])
            return FaceBaselineRecord(
                rel_path=canon_rel,
                tier="error",
                source_label=tier_lbl,
                resolved_path=None,
                exists=False,
                error=f"{tier_lbl} 中存在多个不同的同名{domain_label}包 {canon_rel}，来源歧义：{paths_txt}",
            )
        if len(unique_found) == 1:
            chosen = unique_found[0]
            mix_err = _check_mod_mixing(chosen, tier_lbl)
            if mix_err is not None:
                return FaceBaselineRecord(
                    rel_path=canon_rel,
                    tier="error",
                    source_label=tier_lbl,
                    resolved_path=chosen,
                    exists=True,
                    error=mix_err,
                )
            try:
                dig = _digest_file(chosen, canon_rel)
            except OSError as exc:
                return FaceBaselineRecord(
                    rel_path=canon_rel,
                    tier="error",
                    source_label=tier_lbl,
                    resolved_path=chosen,
                    exists=True,
                    error=f"读取 {tier_lbl} {domain_label}包失败（{chosen}）：{exc}",
                )
            return FaceBaselineRecord(
                rel_path=canon_rel,
                tier=tier_code,
                source_label=f"{tier_lbl} ({chosen})",
                resolved_path=chosen,
                exists=True,
                size=dig.size,
                sha256=dig.sha256,
            )

    return FaceBaselineRecord(
        rel_path=canon_rel,
        tier="none",
        source_label=f"无原版{domain_label}包",
        resolved_path=None,
        exists=False,
    )


def resolve_icon_baseline_pack(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    romfs_root: Path | None,
    *,
    vanilla_raw: Path | None = None,
    mod_a_root: Path | None = None,
    mod_b_root: Path | None = None,
    mod_a_disk_path: Path | None = None,
    mod_b_disk_path: Path | None = None,
) -> FaceBaselineRecord:
    """Resolve the single authoritative read-only baseline archive for one `Icon_{Item,Skill,Job}.arc.zst` pack."""
    return resolve_face_baseline_pack(
        rel_posix,
        van_base,
        van_gd,
        romfs_root,
        vanilla_raw=vanilla_raw,
        mod_a_root=mod_a_root,
        mod_b_root=mod_b_root,
        mod_a_disk_path=mod_a_disk_path,
        mod_b_disk_path=mod_b_disk_path,
        canonical_fn=mmi.canonical_icon_arc_rel,
        domain_label="图标",
    )


_DISPOS_COMPANION_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("GameData/Person.bin", ("個人",)),
    ("GameData/Item.bin", ("アイテム",)),
    ("GameData/Item_P0.bin", ("アイテム",)),
    ("GameData/Item_P1.bin", ("アイテム",)),
    ("GameData/Skill.bin", ("スキル",)),
    ("GameData/Skill_P0.bin", ("スキル",)),
    ("GameData/Skill_P1.bin", ("スキル",)),
    ("GameData/Job.bin", ("兵種", "乗り物")),
    ("GameData/Legion.bin", ("軍団兵",)),
)
_ALL_DISPOS_COMPANION_BINS_LOW: frozenset[str] = frozenset(
    rel.lower() for rel, _tbls in _DISPOS_COMPANION_SPECS
)
_STRICT_COMPANION_BINS_LOW: frozenset[str] = (
    mmi.ALL_ICON_COMPANION_BINS_LOW | _ALL_DISPOS_COMPANION_BINS_LOW
)


def _resolve_companion_vanilla_strict(
    van_base: Path,
    van_gd: Path,
    comp_rel: str,
) -> tuple[Path | None, str | None]:
    """Strictly inspect a vanilla companion BIN (`GameData/<name>.bin`).

    Distinguishes genuinely absent optional files (`(None, None)`) from abnormal paths
    that cannot be safely verified (same-name directory, dangling/live symlink, case
    ambiguity, or unreadable parent directory -> `(None, error_message)`).
    """
    target_name = Path(comp_rel).name
    target_low = target_name.lower()
    if van_gd.is_symlink():
        return None, f"原版 GameData 目录为符号链接，无法安全核验依赖 {comp_rel}：{van_gd}"
    if not van_gd.exists():
        return None, None
    if not van_gd.is_dir():
        return None, f"原版 GameData 路径不是目录，无法安全核验依赖 {comp_rel}：{van_gd}"
    try:
        children = sorted(van_gd.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        return None, f"无法读取原版 GameData 目录以核验依赖 {comp_rel}：{exc}"

    regular_matches: list[Path] = []
    for child in children:
        if mp.is_macos_metadata(child.name):
            continue
        if child.name.lower() != target_low:
            continue
        if child.is_symlink():
            return None, f"原版依赖路径为符号链接（无法安全核验，可能失效或越界）：{comp_rel} ({child})"
        if not child.is_file():
            return None, f"原版依赖路径异常（同名目录或非常规文件）：{comp_rel} ({child})"
        regular_matches.append(child)

    if len(regular_matches) > 1:
        names_txt = " 与 ".join(p.name for p in regular_matches[:3])
        return None, f"原版依赖路径存在大小写歧义：{comp_rel}（{names_txt}）"
    if len(regular_matches) == 1:
        return regular_matches[0], None
    return None, None


def _resolve_icon_companion_vanilla_strict(
    van_base: Path,
    van_gd: Path,
    comp_rel: str,
) -> tuple[Path | None, str | None]:
    """Alias for shared strict vanilla companion BIN inspection (Phase 3F/3G)."""
    return _resolve_companion_vanilla_strict(van_base, van_gd, comp_rel)


def _mod_disk_path(mod_root: Path, files_map: dict[str, FileDigest], canon_rel: str) -> Path:
    dig = files_map.get(canon_rel)
    return mod_root / (dig.source_rel if dig is not None else canon_rel)


def find_vanilla_file(
    van_base: Path,
    van_gd: Path,
    rel_posix: str,
    *,
    van_index: _VanillaPathIndex | None = None,
) -> Path | None:
    """Locate the vanilla baseline file corresponding to a RomFS-relative path, if available."""
    rel = Path(rel_posix)
    parts = rel.parts
    if not parts:
        return None
    if parts[0].lower() == "gamedata":
        cand = van_gd.joinpath(*parts[1:])
        if cand.is_file():
            return cand
    elif parts[0].lower() == "msg" and len(parts) >= 3:
        for cand in (
            van_base / "romfs" / rel,
            van_base / rel,
            van_base.joinpath(*parts[1:]),
        ):
            if cand.is_file():
                return cand
    else:
        for cand in (van_base / "romfs" / rel, van_base / rel):
            if cand.is_file():
                return cand
    if van_index is not None:
        _canon, vpath, ambig = van_index.resolve(rel_posix)
        if ambig is None and vpath is not None and vpath.is_file():
            return vpath
    return None


def _probe_vanilla_file_strict(
    van_base: Path,
    van_gd: Path,
    rel_posix: str,
    *,
    van_index: _VanillaPathIndex | None = None,
) -> tuple[str, Path | None, str]:
    """Strictly inspect a vanilla baseline path without swallowing symlink or permission errors.

    Returns `("present", path, "")`, `("absent", None, "")`, or `("error", None, reason)`.
    """
    parts = Path(rel_posix).parts
    if not parts:
        return "absent", None, ""
    if parts[0].lower() == "gamedata":
        candidates: list[tuple[Path, tuple[str, ...]]] = [(van_gd, parts[1:])]
    elif parts[0].lower() == "msg" and len(parts) >= 3:
        candidates = [
            (van_base / "romfs", parts),
            (van_base, parts),
            (van_base, parts[1:]),
        ]
    else:
        candidates = [
            (van_base / "romfs", parts),
            (van_base, parts),
        ]

    for base_root, segs in candidates:
        if not segs:
            continue
        cur = base_root
        try:
            st_root = os.lstat(cur)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            return "error", None, f"无法访问原版基线路径 {rel_posix}：{exc}"
        if stat.S_ISLNK(st_root.st_mode):
            return "error", None, f"原版基线路径包含符号链接，无法安全读取：{rel_posix}"
        if not stat.S_ISDIR(st_root.st_mode):
            continue

        matched = True
        for seg_idx, seg in enumerate(segs):
            cur = cur / seg
            is_last = seg_idx == len(segs) - 1
            try:
                st = os.lstat(cur)
            except (FileNotFoundError, NotADirectoryError):
                matched = False
                break
            except OSError as exc:
                return "error", None, f"无法访问原版基线路径 {rel_posix}：{exc}"
            if stat.S_ISLNK(st.st_mode):
                return "error", None, f"原版基线路径包含符号链接，无法安全读取：{rel_posix}"
            if is_last:
                if stat.S_ISREG(st.st_mode):
                    return "present", cur, ""
                if stat.S_ISDIR(st.st_mode):
                    matched = False
                    break
                return "error", None, f"原版基线路径不是常规文件：{rel_posix}"
            if not stat.S_ISDIR(st.st_mode):
                matched = False
                break
        if matched:
            return "present", cur, ""

    if van_index is not None:
        _canon, vpath, ambig = van_index.resolve(rel_posix)
        if ambig is not None:
            return "error", None, ambig
        if vpath is not None:
            try:
                st = os.lstat(vpath)
            except (FileNotFoundError, NotADirectoryError):
                return "absent", None, ""
            except OSError as exc:
                return "error", None, f"无法访问原版基线路径 {rel_posix}：{exc}"
            if stat.S_ISLNK(st.st_mode):
                return "error", None, f"原版基线路径包含符号链接，无法安全读取：{rel_posix}"
            if stat.S_ISREG(st.st_mode):
                return "present", vpath, ""
            if not stat.S_ISDIR(st.st_mode):
                return "error", None, f"原版基线路径不是常规文件：{rel_posix}"
        rel_low = rel_posix.lower()
        for err_rel, err_msg in (
            van_index._walk_errors + van_index._symlink_dirs + van_index._symlink_files
        ):
            low = err_rel.lower().rstrip("/")
            if low and (rel_low == low or rel_low.startswith(low + "/")):
                return "error", None, err_msg

    return "absent", None, ""


def _digest_file(path: Path, rel_posix: str, *, disk_rel: str = "") -> FileDigest:
    data = path.read_bytes()
    return FileDigest(
        rel_path=rel_posix,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        disk_rel=disk_rel or rel_posix,
    )


def _scan_mod_root(
    mod_root: Path,
    side_label: str,
) -> tuple[dict[str, FileDigest], list[tuple[str, str]]]:
    """Scan all non-excluded files under a Mod data root without following symlinks.

    Returns `(files_by_disk_rel, issues)` where `issues` is a list of `(rel_path, reason)`
    for directory/file symlinks (valid or broken), read errors, or within-Mod case collisions.
    """
    files: dict[str, FileDigest] = {}
    issues: list[tuple[str, str]] = []
    seen_lower: dict[str, str] = {}

    def _on_walk_error(exc: OSError) -> None:
        bad_p = Path(exc.filename) if exc.filename else mod_root
        try:
            rel_s = bad_p.relative_to(mod_root).as_posix()
            if rel_s == ".":
                rel_s = mod_root.name or "."
        except ValueError:
            rel_s = str(bad_p)
        issues.append((rel_s, f"无法遍历 {side_label} 目录 {rel_s}：{exc}"))

    for dirpath, dirnames, filenames in os.walk(
        mod_root, topdown=True, followlinks=False, onerror=_on_walk_error
    ):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur_dir / dname
            rel = dpath.relative_to(mod_root)
            if mgs.is_excluded_base_mod_file(rel):
                continue
            rel_posix = rel.as_posix()
            if dpath.is_symlink():
                issues.append((
                    rel_posix,
                    f"{side_label} 包含目录符号链接：{rel_posix}（首版不支持符号链接，请将对应素材复制为普通目录后重新分析）",
                ))
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur_dir / fname
            rel = fpath.relative_to(mod_root)
            if mgs.is_excluded_base_mod_file(rel):
                continue
            rel_posix = rel.as_posix()
            if fpath.is_symlink():
                kind_lbl = "失效符号链接" if not fpath.exists() else "文件符号链接"
                issues.append((
                    rel_posix,
                    f"{side_label} 包含{kind_lbl}：{rel_posix}（首版不支持符号链接，请将对应素材复制为普通文件后重新分析）",
                ))
                continue
            if not fpath.is_file():
                continue
            lkey = rel_posix.lower()
            if lkey in seen_lower and seen_lower[lkey] != rel_posix:
                issues.append((
                    rel_posix,
                    f"{side_label} 存在大小写冲突路径：{seen_lower[lkey]!r} 与 {rel_posix!r}",
                ))
                continue
            seen_lower[lkey] = rel_posix
            try:
                files[rel_posix] = _digest_file(fpath, rel_posix, disk_rel=rel_posix)
            except OSError as exc:
                issues.append((rel_posix, f"读取 {side_label} 文件失败：{exc}"))
    return files, issues


def _verify_inputs_unchanged_structured(plan: MergePlan) -> list[mmpf.InputDriftRecord]:
    """Re-scan Mod A, Mod B, and referenced vanilla files and return structured drift records."""
    drifts: list[mmpf.InputDriftRecord] = []

    def _add(source: str, rel_path: str, change_kind: str, message: str) -> None:
        drifts.append(mmpf.InputDriftRecord(source=source, rel_path=rel_path, change_kind=change_kind, message=message))

    for side_lbl, side_key, root, expected_map in (
        ("Mod A", "mod_a", plan.mod_a_root, plan.mod_a_files),
        ("Mod B", "mod_b", plan.mod_b_root, plan.mod_b_files),
    ):
        if not root.is_dir():
            _add(side_key, "", "root_missing", f"{side_lbl} 目录已不存在：{root}")
            continue
        cur_map, scan_issues = _scan_mod_root(root, side_lbl)
        for rel_s, msg in scan_issues:
            _add(side_key, rel_s, "scan_error", msg)
        expected_by_disk = {dig.source_rel: dig for dig in expected_map.values()}
        added = sorted(set(cur_map) - set(expected_by_disk))
        removed = sorted(set(expected_by_disk) - set(cur_map))
        for r in added:
            _add(side_key, cur_map[r].rel_path, "added", f"{side_lbl} 新增了文件：{r}")
        for r in removed:
            _add(side_key, expected_by_disk[r].rel_path, "removed", f"{side_lbl} 移除了文件：{r}")
        for disk_rel in sorted(set(cur_map) & set(expected_by_disk)):
            if cur_map[disk_rel].sha256 != expected_by_disk[disk_rel].sha256:
                _add(side_key, expected_by_disk[disk_rel].rel_path, "modified", f"{side_lbl} 文件内容已变更：{disk_rel}")

    van_index = _VanillaPathIndex(plan.vanilla_root, plan.vanilla_gamedata)
    checked_van: set[str] = set()
    for rel, expected_dig in sorted(plan.vanilla_files.items()):
        checked_van.add(rel)
        if rel.lower() in _STRICT_COMPANION_BINS_LOW:
            vp, comp_dep_err = _resolve_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, rel
            )
            if comp_dep_err is not None:
                _add("vanilla", rel, "companion_dep_error", f"原版基线依赖路径异常：{comp_dep_err}")
                continue
            if vp is None or not vp.is_file():
                _add("vanilla", rel, "removed", f"原版基线文件已缺失：{rel}")
                continue
        else:
            v_state, vp, v_err = _probe_vanilla_file_strict(
                plan.vanilla_root, plan.vanilla_gamedata, rel, van_index=van_index
            )
            if v_state == "error":
                if expected_dig.sha256 != "__READ_ERROR__":
                    _add("vanilla", rel, "read_error", v_err)
                continue
            if v_state == "absent" or vp is None:
                _add("vanilla", rel, "removed", f"原版基线文件已缺失：{rel}")
                continue
        try:
            cur_dig = _digest_file(vp, rel)
        except OSError as exc:
            if expected_dig.sha256 != "__READ_ERROR__":
                _add("vanilla", rel, "read_error", f"原版基线文件读取失败：{rel}（{exc}）")
            continue
        if cur_dig.sha256 != expected_dig.sha256 or cur_dig.size != expected_dig.size:
            _add("vanilla", rel, "modified", f"原版基线文件内容已变更：{rel}")

    if plan.track_vanilla_terrains:
        cur_terr_rels = {canon for canon, _vp in van_index.iter_matching(mmt.is_terrain_rel_path)}
        prev_terr_rels = set(plan.vanilla_terrain_rels)
        for added_rel in sorted(cur_terr_rels - prev_terr_rels):
            _add("vanilla", added_rel, "added", f"原版基线新增了地形文件：{added_rel}")
        for removed_rel in sorted(prev_terr_rels - cur_terr_rels):
            if removed_rel not in checked_van:
                _add("vanilla", removed_rel, "removed", f"原版基线地形文件已缺失：{removed_rel}")
        prev_scan_errs = set(plan.vanilla_terrain_scan_errors)
        for scan_err in van_index.terrain_scan_issues():
            if scan_err not in prev_scan_errs:
                _add("vanilla", "GameData/Terrains", "scan_error", scan_err)

    if plan.track_vanilla_dispos:
        cur_disp_rels = {canon for canon, _vp in van_index.iter_matching(_is_dispos_bin)}
        prev_disp_rels = set(plan.vanilla_dispos_rels)
        for added_rel in sorted(cur_disp_rels - prev_disp_rels):
            _add("vanilla", added_rel, "added", f"原版基线新增了出击配置文件：{added_rel}")
        for removed_rel in sorted(prev_disp_rels - cur_disp_rels):
            if removed_rel not in checked_van:
                _add("vanilla", removed_rel, "removed", f"原版基线出击配置文件已缺失：{removed_rel}")
        prev_disp_errs = set(plan.vanilla_dispos_scan_errors)
        for scan_err in van_index.dispos_scan_issues():
            if scan_err not in prev_disp_errs:
                _add("vanilla", "GameData/Dispos", "scan_error", scan_err)

    for abs_comp in plan.tracked_absent_companions:
        if abs_comp in checked_van:
            continue
        if abs_comp.lower() in _STRICT_COMPANION_BINS_LOW:
            vp, comp_dep_err = _resolve_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, abs_comp
            )
            if comp_dep_err is not None:
                _add("vanilla", abs_comp, "companion_dep_error", f"原版基线依赖路径异常：{comp_dep_err}")
                continue
        else:
            vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, abs_comp, van_index=van_index)
        if vp is not None and vp.is_file():
            _add("vanilla", abs_comp, "companion_added", f"原版基线新增了引用校验依赖文件：{abs_comp}")

    for rel in sorted(
        (set(plan.mod_a_files) | set(plan.mod_b_files) | set(plan.tracked_absent_resources)) - checked_van
    ):
        if mmf.is_face_arc_rel_path(rel) or mmi.is_icon_arc_rel_path(rel):
            continue
        v_state, _vp, v_err = _probe_vanilla_file_strict(
            plan.vanilla_root, plan.vanilla_gamedata, rel, van_index=van_index
        )
        if v_state == "error":
            _add("vanilla", rel, "read_error", v_err)
        elif v_state == "present":
            _add("vanilla", rel, "added", f"原版基线新增了可比文件：{rel}")

    # Re-verify every Face*.arc.zst & Icon_*.arc.zst baseline source
    for domain_lbl, src_key, recs, resolve_fn in (
        ("头像", "face_baseline", plan.face_baseline_records, resolve_face_baseline_pack),
        ("图标", "icon_baseline", plan.icon_baseline_records, resolve_icon_baseline_pack),
    ):
        for rel, rec in sorted(recs.items()):
            a_dp = _mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel) if rel in plan.mod_a_files else None
            b_dp = _mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel) if rel in plan.mod_b_files else None
            cur_rec = resolve_fn(
                rel,
                plan.vanilla_root,
                plan.vanilla_gamedata,
                plan.romfs_root,
                vanilla_raw=plan.vanilla_raw or plan.vanilla_root,
                mod_a_root=plan.mod_a_root,
                mod_b_root=plan.mod_b_root,
                mod_a_disk_path=a_dp,
                mod_b_disk_path=b_dp,
            )
            eff_src = "romfs" if (rec.tier == "romfs" or cur_rec.tier == "romfs") else src_key
            if cur_rec.tier == "error":
                _add(eff_src, rel, "baseline_error", f"{domain_lbl}基线来源校验异常 ({rel})：{cur_rec.error}")
                continue
            if cur_rec.tier != rec.tier or cur_rec.exists != rec.exists:
                _add(
                    eff_src,
                    rel,
                    "baseline_changed",
                    f"{domain_lbl}基线来源已发生变化 ({rel})：分析时={rec.source_label}，当前={cur_rec.source_label}",
                )
                continue
            if rec.exists and cur_rec.exists:
                assert rec.resolved_path is not None and cur_rec.resolved_path is not None
                if not _same_optional_root(rec.resolved_path, cur_rec.resolved_path):
                    _add(
                        eff_src,
                        rel,
                        "baseline_replaced",
                        f"{domain_lbl}基线文件路径已替换 ({rel})：分析时={rec.resolved_path}，当前={cur_rec.resolved_path}",
                    )
                elif cur_rec.sha256 != rec.sha256:
                    _add(eff_src, rel, "modified", f"{domain_lbl}基线文件内容已变更 ({rel})：{cur_rec.resolved_path}")

    return drifts


def verify_inputs_unchanged(plan: MergePlan) -> list[str]:
    """Re-scan Mod A, Mod B, and referenced vanilla files and return human-readable drift messages."""
    return [rec.message for rec in _verify_inputs_unchanged_structured(plan)]


_ORIG_VERIFY_INPUTS_UNCHANGED = verify_inputs_unchanged
