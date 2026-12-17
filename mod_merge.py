"""mod_merge.py - Headless (no-Tk) two-Mod three-way merge analysis and export engine.

Phase 1: Read-only analysis (`analyze_merge`) producing a deterministic `MergePlan`
with input manifests/digests, Chinese-preferred display labels (keeping raw IDs),
auto-merged items, uniquely-identified resolvable field conflicts, and blockers.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Callable

import gamedata_bin as gb
import job_config as jc
import map_config as mc
import merge_adapters as ma
import mod_global_save as mgs
import mod_merge_face as mmf
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_project as mp
import mod_session_base as msb
import mod_tool as mt
import msbt
import skill_config as skc

HERE = Path(__file__).resolve().parent

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})

_FIELD_ZH_LABELS: dict[str, str] = {
    "HP": "HP",
    "力": "力量",
    "魔力": "魔力",
    "技": "技巧",
    "速さ": "速度",
    "幸運": "幸运",
    "守備": "防守",
    "魔防": "魔防",
    "魅力": "魅力",
    "移動": "移动力",
    "視界": "视野",
    "名前": "名称键",
    "ヘルプ": "说明键",
    "通し番号": "通行编号",
    "兵種": "兵种",
    "乗り物": "坐骑",
    "支援効果": "支援效果",
    "支援関係": "支援关系",
    "下級職": "下级职",
    "上級職": "上级职",
    "下馬先": "下马兵种",
    "所持スキル": "所持特技",
    "装備スキル": "装备特技",
    "使用スキル": "使用特技",
    "付与スキル": "赋予特技",
    "解除スキル": "解除特技",
    "必要スキル": "必要特技",
    "禁止スキル": "禁止特技",
    "落下アイテム": "掉落道具",
    "初期アイテム": "初始道具",
    "専用装備": "专用装备",
    "CC必要アイテム": "转职道具",
    "CC表示武器": "转职展示武器",
    "CC禁止キャラ": "转职禁止角色",
    "自動騎乗": "自动骑乘",
    "軍団兵": "军团兵",
    "計略": "计策",
    "威力": "威力",
    "命中": "命中",
    "必殺": "必杀",
    "重さ": "重量",
    "射程": "射程",
    "耐久": "耐久",
    "価格": "价格",
    "物攻": "物攻",
    "魔攻": "魔攻",
    "物防": "物防",
    "回避": "回避",
    "必避": "必避",
    "攻速": "攻速",
    "相性(縦軸と横軸の並び、数を揃える)": "支援相性",
}

_STATUS_LABELS: dict[str, str] = {
    "auto_a": "采用 A",
    "auto_b": "采用 B",
    "auto_same": "两侧一致",
    "auto_remap": "自动重排",
    "row_add_a": "新增(A)",
    "row_add_b": "新增(B)",
    "row_add_same": "两侧同新增",
    "row_del_a": "删除(A)",
    "row_del_b": "删除(B)",
    "row_del_same": "两侧同删除",
    "msbt_add_a": "新增标签(A)",
    "msbt_add_b": "新增标签(B)",
    "msbt_add_same": "两侧同新增",
    "msbt_del_a": "删除标签(A)",
    "msbt_del_b": "删除标签(B)",
    "msbt_del_same": "两侧同删除",
    "terrain_add_a": "新增覆盖(A)",
    "terrain_add_b": "新增覆盖(B)",
    "terrain_add_same": "两侧同新增覆盖",
    "terrain_del_a": "移除覆盖(A)",
    "terrain_del_b": "移除覆盖(B)",
    "terrain_del_same": "两侧同移除覆盖",
    "terrain_submap_add_a": "新增子地图(A)",
    "terrain_submap_add_b": "新增子地图(B)",
    "terrain_submap_add_same": "两侧同新增子地图",
    "face_add_a": "新增贴图(A)",
    "face_add_b": "新增贴图(B)",
    "face_add_same": "两侧同新增",
    "face_del_a": "删除贴图(A)",
    "face_del_b": "删除贴图(B)",
    "face_del_same": "两侧同删除",
    "conflict": "待解决冲突",
    "blocker": "阻断",
}

_G0_MARKER_FILES = frozenset({"resources.bin", "resource-manifest.json"})
_PATCH_PROJECT_MARKERS = ("mod.json",)
_RELIANCE_COL = "相性(縦軸と横軸の並び、数を揃える)"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MergeError(ValueError):
    """Base error for two-Mod merge analysis and export."""


class MergeInputError(MergeError):
    """Invalid vanilla / Mod A / Mod B input (missing, G0, patch project, incompatible)."""


class MergeStaleInputError(MergeError):
    """One or more input files changed on disk since `analyze_merge` ran."""


class MergeConflictUnresolvedError(MergeError):
    """One or more conflicts lack a valid user choice (`A`, `B`, or `BASE`)."""


class MergeBlockedError(MergeError):
    """Plan contains one or more structural/resource blockers that prevent export."""


class MergeValidationError(MergeError):
    """Post-merge binary, structural, reference, or readback validation error."""


class MergePathError(MergeError):
    """Export target directory protection, non-empty, G0, or source-overlap error."""


class MergeCancelledError(MergeError):
    """Merge export was safely cancelled before final delivery."""


_PERSON_SENTINELS = frozenset({"", "PID_無し"})


# ---------------------------------------------------------------------------
# Stable IDs & Data Models
# ---------------------------------------------------------------------------

def make_conflict_id(
    rel_path: str,
    table: str,
    group: str,
    row_id: str,
    field_name: str,
) -> str:
    """Build a collision-free canonical conflict identifier from stable structural keys."""
    return json.dumps(
        [rel_path, table, group, row_id, field_name],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def format_value_full(val: Any) -> str:
    """Format a typed GameData value cleanly without lossy truncation."""
    if val is None:
        return "—"
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, float):
        return f"{val:.6g}"
    return str(val)


def format_value_short(val: Any, max_len: int = 44) -> str:
    """Format a value for compact table display, abbreviating long strings/arrays."""
    full = format_value_full(val).replace("\r\n", "\n").replace("\n", " ↵ ")
    if len(full) <= max_len:
        return full
    return full[: max_len - 1] + "…"


@dataclass(frozen=True)
class FileDigest:
    """Recorded disk metadata and SHA-256 content digest for an input file."""

    rel_path: str
    size: int
    sha256: str
    disk_rel: str = ""

    @property
    def source_rel(self) -> str:
        return self.disk_rel or self.rel_path


@dataclass
class MergeItem:
    """Single preview row: auto-merged change, resolvable field conflict, or blocker."""

    item_id: str
    kind: str  # "auto" | "conflict" | "blocker"
    rel_path: str
    table: str
    group: str
    row_id: str
    row_key: str
    row_display: str
    field: str
    field_display: str
    base_val: Any
    a_val: Any
    b_val: Any
    auto_result: Any
    status: str
    status_label: str
    reason: str = ""
    conflict_id: str | None = None
    base_absent: bool = False
    face_meta: dict[str, Any] | None = None


@dataclass(frozen=True)
class FaceBaselineRecord:
    """Recorded disk resolution & digest of the baseline source for one `Face*.arc.zst` pack."""

    rel_path: str
    tier: str  # "romfs" | "vanilla" | "none" | "error"
    source_label: str
    resolved_path: Path | None
    exists: bool
    size: int = 0
    sha256: str = ""
    error: str = ""


@dataclass
class FilePlan:
    """Per-file merge plan and itemized breakdown."""

    rel_path: str
    category: str  # "bin" | "person_reliance" | "resource" | "special"
    in_vanilla: bool
    in_a: bool
    in_b: bool
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "merge_bin" | "merge_person_reliance" | "blocked"
    auto_count: int = 0
    conflict_count: int = 0
    blocker_count: int = 0
    items: list[MergeItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class MergePlan:
    """Immutable-intent analysis result consumed by UI preview and Phase 2 export."""

    vanilla_root: Path
    vanilla_gamedata: Path
    mod_a_raw: Path
    mod_a_root: Path
    mod_b_raw: Path
    mod_b_root: Path
    romfs_root: Path | None
    mod_a_files: dict[str, FileDigest]
    mod_b_files: dict[str, FileDigest]
    vanilla_files: dict[str, FileDigest]
    files: dict[str, FilePlan]
    unchanged_files: list[str]
    items: list[MergeItem]
    conflicts: dict[str, MergeItem]
    blockers: list[MergeItem]
    baseline_notices: list[str]
    baseline_version_verified: bool = False
    warnings: list[str] = field(default_factory=list)
    warning_details: list[str] = field(default_factory=list)
    person_slot_remaps: dict[str, dict[str, int]] = field(default_factory=dict)
    track_vanilla_terrains: bool = False
    vanilla_terrain_rels: tuple[str, ...] = ()
    vanilla_terrain_scan_errors: tuple[str, ...] = ()
    face_baseline_records: dict[str, FaceBaselineRecord] = field(default_factory=dict)
    vanilla_raw: Path | None = None

    @property
    def total_files_count(self) -> int:
        return len(self.files)

    @property
    def auto_count(self) -> int:
        return sum(1 for it in self.items if it.kind == "auto")

    @property
    def conflict_count(self) -> int:
        return len(self.conflicts)

    @property
    def blocker_count(self) -> int:
        return len(self.blockers)

    def unresolved_conflicts(self, choices: dict[str, str]) -> list[str]:
        return [
            cid
            for cid in self.conflicts
            if choices.get(cid) not in VALID_CHOICES
        ]

    def unresolved_count(self, choices: dict[str, str]) -> int:
        return len(self.unresolved_conflicts(choices))

    def can_export(self, choices: dict[str, str]) -> bool:
        return self.blocker_count == 0 and self.unresolved_count(choices) == 0


# ---------------------------------------------------------------------------
# Chinese Name Resolver (session-free, graceful fallback)
# ---------------------------------------------------------------------------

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


def _normalize_new_romfs_rel(rel_posix: str) -> str:
    """Normalize standard top-level RomFS folder casing for brand-new (non-vanilla) files."""
    if mmf.is_face_arc_rel_path(rel_posix):
        return mmf.canonical_face_arc_rel(rel_posix)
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
) -> FaceBaselineRecord:
    """Resolve the single authoritative read-only baseline archive for one `Face*.arc.zst` pack.

    Priority (independent per pack):
      1. Explicit read-only `romfs_root` (accepts `romfs` itself or outer directory containing `romfs/`).
      2. Selected vanilla baseline (`vanilla_raw`, `vanilla_raw/romfs`, `van_base/romfs`, `van_base`, `van_gd.parent`).
    Never falls back to working directory (`HERE`), active Mod, or another expression pack.
    """
    canon_rel = mmf.canonical_face_arc_rel(rel_posix)

    def _check_mod_mixing(p: Path, tier_lbl: str) -> str | None:
        for mlbl, mroot, mfile in (
            ("Mod A", mod_a_root, mod_a_disk_path),
            ("Mod B", mod_b_root, mod_b_disk_path),
        ):
            if mfile is not None and mfile.exists() and msb.same_fs_entry(p, mfile):
                return f"{tier_lbl} 选中的头像基线包与 {mlbl} 指向同一文件，禁止与源 Mod 混用：{p}"
            if mroot is not None and _path_mixes_with_mod(p, mroot):
                return f"{tier_lbl} 选中的头像基线包位于 {mlbl} 目录内，禁止与源 Mod 混用：{p}"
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
                error=f"{tier_lbl} 中存在多个不同的同名头像包 {canon_rel}，来源歧义：{paths_txt}",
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
                    error=f"读取 {tier_lbl} 头像包失败（{chosen}）：{exc}",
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
        source_label="无原版头像包",
        resolved_path=None,
        exists=False,
    )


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


def verify_inputs_unchanged(plan: MergePlan) -> list[str]:
    """Re-scan Mod A, Mod B, and referenced vanilla files and return human-readable drift messages."""
    drifts: list[str] = []

    for side_lbl, root, expected_map in (
        ("Mod A", plan.mod_a_root, plan.mod_a_files),
        ("Mod B", plan.mod_b_root, plan.mod_b_files),
    ):
        if not root.is_dir():
            drifts.append(f"{side_lbl} 目录已不存在：{root}")
            continue
        cur_map, scan_issues = _scan_mod_root(root, side_lbl)
        for _rel, msg in scan_issues:
            drifts.append(msg)
        expected_by_disk = {dig.source_rel: dig for dig in expected_map.values()}
        added = sorted(set(cur_map) - set(expected_by_disk))
        removed = sorted(set(expected_by_disk) - set(cur_map))
        for r in added[:5]:
            drifts.append(f"{side_lbl} 新增了文件：{r}")
        for r in removed[:5]:
            drifts.append(f"{side_lbl} 移除了文件：{r}")
        for disk_rel in sorted(set(cur_map) & set(expected_by_disk)):
            if cur_map[disk_rel].sha256 != expected_by_disk[disk_rel].sha256:
                drifts.append(f"{side_lbl} 文件内容已变更：{disk_rel}")

    van_index = _VanillaPathIndex(plan.vanilla_root, plan.vanilla_gamedata)
    checked_van: set[str] = set()
    for rel, expected_dig in sorted(plan.vanilla_files.items()):
        checked_van.add(rel)
        vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel, van_index=van_index)
        if vp is None or not vp.is_file():
            drifts.append(f"原版基线文件已缺失：{rel}")
            continue
        try:
            cur_dig = _digest_file(vp, rel)
        except OSError as exc:
            if expected_dig.sha256 != "__READ_ERROR__":
                drifts.append(f"原版基线文件读取失败：{rel}（{exc}）")
            continue
        if cur_dig.sha256 != expected_dig.sha256:
            drifts.append(f"原版基线文件内容已变更：{rel}")

    if plan.track_vanilla_terrains:
        cur_terr_rels = {canon for canon, _vp in van_index.iter_matching(mmt.is_terrain_rel_path)}
        prev_terr_rels = set(plan.vanilla_terrain_rels)
        for added_rel in sorted(cur_terr_rels - prev_terr_rels):
            drifts.append(f"原版基线新增了地形文件：{added_rel}")
        for removed_rel in sorted(prev_terr_rels - cur_terr_rels):
            if removed_rel not in checked_van:
                drifts.append(f"原版基线地形文件已缺失：{removed_rel}")
        prev_scan_errs = set(plan.vanilla_terrain_scan_errors)
        for scan_err in van_index.terrain_scan_issues():
            if scan_err not in prev_scan_errs:
                drifts.append(scan_err)

    for rel in sorted((set(plan.mod_a_files) | set(plan.mod_b_files)) - checked_van):
        if mmf.is_face_arc_rel_path(rel):
            continue
        vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel, van_index=van_index)
        if vp is not None and vp.is_file():
            drifts.append(f"原版基线新增了可比文件：{rel}")

    # Re-verify every Face*.arc.zst baseline source (including external RomFS priority, replacement, deletion, or new pack)
    for rel, rec in sorted(plan.face_baseline_records.items()):
        a_dp = _mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel) if rel in plan.mod_a_files else None
        b_dp = _mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel) if rel in plan.mod_b_files else None
        cur_rec = resolve_face_baseline_pack(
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
        if cur_rec.tier == "error":
            drifts.append(f"头像基线来源校验异常 ({rel})：{cur_rec.error}")
            continue
        if cur_rec.tier != rec.tier or cur_rec.exists != rec.exists:
            drifts.append(
                f"头像基线来源已发生变化 ({rel})：分析时={rec.source_label}，当前={cur_rec.source_label}"
            )
            continue
        if rec.exists and cur_rec.exists:
            assert rec.resolved_path is not None and cur_rec.resolved_path is not None
            if not _same_optional_root(rec.resolved_path, cur_rec.resolved_path):
                drifts.append(
                    f"头像基线文件路径已替换 ({rel})：分析时={rec.resolved_path}，当前={cur_rec.resolved_path}"
                )
            elif cur_rec.sha256 != rec.sha256:
                drifts.append(f"头像基线文件内容已变更 ({rel})：{cur_rec.resolved_path}")

    return drifts


# ---------------------------------------------------------------------------
# Phase 1: Read-Only Analysis Engine
# ---------------------------------------------------------------------------

def _is_gamedata_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and rel_posix.lower().endswith(".bin")


def _is_special_data_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and parts[-1].lower() == "data.bin"


def _bins_structurally_equal(van_bf: gb.BinFile, mod_bf: gb.BinFile) -> bool:
    """Return True iff table set, schemas (kind & field names/types), and contents match vanilla."""
    v_map = {t.name: t for t in van_bf.tables}
    m_map = {t.name: t for t in mod_bf.tables}
    if set(v_map) != set(m_map):
        return False
    for name, vt in v_map.items():
        mt = m_map[name]
        if vt.kind != mt.kind:
            return False
        if [(f.unique_name, f.ftype) for f in vt.fields] != [(f.unique_name, f.ftype) for f in mt.fields]:
            return False
    return not bool(gb.diff_bins(van_bf, mod_bf).get("tables"))


def _make_blocker_item(
    rel_path: str,
    reason: str,
    *,
    table: str = "",
    group: str = "",
    row_key: str = "",
    row_display: str = "",
    field_name: str = "",
    field_display: str = "",
    base_val: Any = None,
    a_val: Any = None,
    b_val: Any = None,
    seq: int = 0,
) -> MergeItem:
    bid = json.dumps(
        ["blocker", rel_path, table, group, row_key, field_name, seq],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return MergeItem(
        item_id=bid,
        kind="blocker",
        rel_path=rel_path,
        table=table,
        group=group,
        row_id="",
        row_key=row_key,
        row_display=row_display or row_key,
        field=field_name,
        field_display=field_display or field_name,
        base_val=base_val,
        a_val=a_val,
        b_val=b_val,
        auto_result=None,
        status="blocker",
        status_label=_STATUS_LABELS["blocker"],
        reason=reason,
        conflict_id=None,
    )


def _event_to_merge_item(
    rel_path: str,
    ev: dict[str, Any],
    resolver: MergeNameResolver,
    seq: int,
) -> MergeItem:
    table = str(ev.get("table", ""))
    group = str(ev.get("group", ""))
    row_key = str(ev.get("row", ""))
    row_id = str(ev.get("row_id", ""))
    fname = str(ev.get("field", ""))
    status = str(ev.get("status", "auto_a"))
    iid = json.dumps(
        ["auto", rel_path, table, group, row_id or row_key, fname, seq],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return MergeItem(
        item_id=iid,
        kind="auto",
        rel_path=rel_path,
        table=table,
        group=group,
        row_id=row_id,
        row_key=row_key,
        row_display=resolver.format_object(row_key) if row_key else "",
        field=fname,
        field_display=resolver.format_field(fname) if fname else "",
        base_val=ev.get("base"),
        a_val=ev.get("incoming"),
        b_val=ev.get("ours"),
        auto_result=ev.get("result"),
        status=status,
        status_label=_STATUS_LABELS.get(status, status),
        reason=str(ev.get("reason", "")),
        conflict_id=None,
    )


def _conflict_dict_to_merge_item(
    rel_path: str,
    c: dict[str, Any],
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq: int,
) -> MergeItem:
    table = str(c.get("table", ""))
    group = str(c.get("group", ""))
    row_key = str(c.get("row", ""))
    row_id = str(c.get("row_id", ""))
    fname = str(c.get("field", ""))
    reason = str(c.get("reason", "结构冲突"))
    resolvable = bool(c.get("resolvable")) and bool(fname) and bool(row_id)

    row_disp = resolver.format_object(row_key) if row_key else (group or table)
    field_disp = resolver.format_field(fname) if fname else ""

    if resolvable:
        cid = make_conflict_id(rel_path, table, group, row_id, fname)
        if cid in seen_cids:
            # Ambiguous duplicate conflict identity -> block rather than overwrite
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复冲突标识：{table}/{group}/{row_key}.{fname}",
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_disp,
                field_name=fname,
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id,
            row_key=row_key,
            row_display=row_disp,
            field=fname,
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=_STATUS_LABELS["conflict"],
            reason="A 与 B 将同一字段修改为不同值，请选择采用 A、采用 B 或恢复原版",
            conflict_id=cid,
        )

    return _make_blocker_item(
        rel_path,
        _translate_conflict_reason(reason),
        table=table,
        group=group,
        row_key=row_key,
        row_display=row_disp,
        field_name=fname,
        field_display=field_disp,
        base_val=c.get("base"),
        a_val=c.get("incoming"),
        b_val=c.get("ours"),
        seq=seq,
    )


def _translate_conflict_reason(reason: str) -> str:
    """Make internal merge_adapters conflict reasons clear in Chinese while preserving details."""
    mapping = {
        "both mods added same key with different contents": "A 与 B 新增了相同键但内容不同，首版不提供结构修复",
        "deleted in incoming, modified in ours": "A 删除了该记录而 B 修改了该记录（删除与修改冲突）",
        "modified in incoming, deleted in ours": "A 修改了该记录而 B 删除了该记录（删除与修改冲突）",
        "both mods added same group with different contents": "A 与 B 新增了同名分组但内容不同",
        "ambiguous row identity for field conflict": "行身份不明确，无法唯一定位冲突字段",
        "ambiguous row identity: anonymous rows modified or removed on both sides": "行身份不明确：匿名行在 A 与 B 中均有改动或删除，无法唯一对齐",
    }
    if reason in mapping:
        return mapping[reason]
    if reason.startswith("ambiguous duplicate row identity"):
        return f"行身份不明确（重复键行在 A 与 B 中均有改动）：{reason}"
    if reason.startswith("fixed-stage row count mismatch"):
        return f"固定阶段表行数不兼容：{reason}"
    if reason.startswith("duplicate カテゴリ in 成長リスト"):
        return f"成长表存在重复类别：{reason}"
    if reason.startswith("ambiguous") or reason.startswith("reused excel_row"):
        return f"商店行身份不明确：{reason}"
    if reason.startswith("table ") and "missing from" in reason:
        return f"表结构不兼容：{reason}"
    if reason.startswith("unsupported newly added sub-table "):
        return f"表结构不兼容（不支持新增子表）：{reason}"
    if reason == "both mods added same table with different contents":
        return "A 与 B 新增了同名数据表但内容不同"
    return reason


def _check_person_reliance_post_integrity(
    van_p_bf: gb.BinFile,
    merged_p_bytes: bytes,
    van_r_bf: gb.BinFile | None,
    merged_r_bytes: bytes | None,
    *,
    person_conflict_fields: set[tuple[str, str]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Verify readback integrity and Person<->Reliance consistency.

    Returns `(person_blockers, reliance_blockers)` as lists of `(row_key, reason)`.
    """
    p_blockers: list[tuple[str, str]] = []
    r_blockers: list[tuple[str, str]] = []

    try:
        mt.verify_raw_bin_bytes(merged_p_bytes)
        mp_bf = gb.read_bin(merged_p_bytes)
    except Exception as exc:
        p_blockers.append(("Person.bin", f"合并后 Person.bin 回读校验失败：{exc}"))
        return p_blockers, r_blockers

    vp_tbl = van_p_bf.table("個人")
    mp_tbl = mp_bf.table("個人")
    if vp_tbl is None or mp_tbl is None:
        p_blockers.append(("Person.bin", "Person.bin 缺少 '個人' 表"))
        return p_blockers, r_blockers

    # Check FNV-1 64-bit / low-32-bit PID hash collisions across all merged PIDs
    seen64: dict[int, str] = {}
    seen32: dict[int, str] = {}
    van_pids = {r.key for r in vp_tbl.rows if r.key}
    for r in mp_tbl.rows:
        if not r.key:
            continue
        h64 = ma.fnv1_64(r.key)
        h32 = h64 & 0xFFFFFFFF
        if h64 in seen64 and seen64[h64] != r.key:
            if r.key not in van_pids or seen64[h64] not in van_pids:
                p_blockers.append((r.key, f"角色 PID 64 位哈希冲突：{r.key} 与 {seen64[h64]}"))
        elif h32 in seen32 and seen32[h32] != r.key:
            if r.key not in van_pids or seen32[h32] not in van_pids:
                p_blockers.append((r.key, f"角色 PID 低 32 位哈希冲突 (0x{h32:08X})：{r.key} 与 {seen32[h32]}"))
        seen64.setdefault(h64, r.key)
        seen32.setdefault(h32, r.key)

    # Check newly introduced duplicate non-zero 通し番号
    van_serial_holders: dict[int, set[str]] = {}
    for r in vp_tbl.rows:
        ser = int(r.values.get("通し番号", 0) or 0)
        if ser > 0 and r.key:
            van_serial_holders.setdefault(ser, set()).add(r.key)
    merged_serial_holders: dict[int, list[str]] = {}
    for r in mp_tbl.rows:
        ser = int(r.values.get("通し番号", 0) or 0)
        if ser > 0 and r.key:
            merged_serial_holders.setdefault(ser, []).append(r.key)
    for ser, holders in sorted(merged_serial_holders.items()):
        if len(holders) > 1:
            van_h = van_serial_holders.get(ser, set())
            if set(holders) != van_h:
                # Skip only if every involved row has an unresolved conflict on 通し番号
                if not all((pid, "通し番号") in person_conflict_fields for pid in holders):
                    p_blockers.append((
                        ", ".join(holders[:3]),
                        f"合并后角色通行编号（通し番号={ser}）发生碰撞：{', '.join(holders[:5])}",
                    ))

    # Reliance readback & square matrix check
    mr_bf: gb.BinFile | None = None
    if merged_r_bytes is not None:
        try:
            mt.verify_raw_bin_bytes(merged_r_bytes)
            mr_bf = gb.read_bin(merged_r_bytes)
        except Exception as exc:
            r_blockers.append(("Reliance.bin", f"合并后 Reliance.bin 回读校验失败：{exc}"))
            return p_blockers, r_blockers
        sup = mr_bf.table("支援一覧")
        if sup is None:
            r_blockers.append(("Reliance.bin", "合并后 Reliance.bin 缺少 '支援一覧' 表"))
            return p_blockers, r_blockers
        keys = [r.key for r in sup.rows]
        dim = len(keys)
        if any(not k for k in keys) or len(set(keys)) != dim:
            r_blockers.append(("支援一覧", "合并后 Reliance.bin::支援一覧 存在空键或重复 RID"))
        for r in sup.rows:
            vec = r.values.get(_RELIANCE_COL)
            if not isinstance(vec, list) or len(vec) != dim:
                r_blockers.append((
                    r.key or "支援一覧",
                    f"合并后 Reliance.bin::支援一覧 矩阵维度不一致（行 {r.key} 长度 {len(vec) if isinstance(vec, list) else '无效'} != {dim}）",
                ))
                break

    # Cross-check Person.支援関係 against final Reliance.支援一覧
    eff_r_bf = mr_bf if mr_bf is not None else van_r_bf
    if eff_r_bf is not None and van_r_bf is not None:
        eff_sup = eff_r_bf.table("支援一覧")
        van_sup = van_r_bf.table("支援一覧")
        if eff_sup is not None and van_sup is not None:
            final_rids = {r.key for r in eff_sup.rows if r.key}
            van_rids = {r.key for r in van_sup.rows if r.key}
            van_p_by_key = {r.key: r for r in vp_tbl.rows if r.key}
            for r in mp_tbl.rows:
                if not r.key:
                    continue
                if (r.key, "支援関係") in person_conflict_fields:
                    continue
                rel_id = str(r.values.get("支援関係", "") or "")
                if not rel_id or rel_id == "RID_無し":
                    continue
                vr = van_p_by_key.get(r.key)
                van_rel_id = str(vr.values.get("支援関係", "") or "") if vr is not None else ""
                was_preexisting_invalid = (vr is not None and van_rel_id == rel_id and rel_id not in van_rids)
                if rel_id not in final_rids and not was_preexisting_invalid:
                    p_blockers.append((
                        r.key,
                        f"角色 {r.key} 的支援关系 {rel_id} 在合并后的 Reliance.bin::支援一覧 中不存在，无法确认对应关系",
                    ))

    return p_blockers, r_blockers


def _analyze_person_and_reliance(
    van_base: Path,
    van_gd: Path,
    mod_a_root: Path,
    mod_b_root: Path,
    a_files: dict[str, FileDigest],
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[dict[str, FilePlan], list[str], dict[str, dict[str, int]]]:
    """Analyze coordinated `GameData/Person.bin` + `GameData/Reliance.bin` merge."""
    p_rel = "GameData/Person.bin"
    r_rel = "GameData/Reliance.bin"
    in_a_p = p_rel in a_files
    in_b_p = p_rel in b_files
    in_a_r = r_rel in a_files
    in_b_r = r_rel in b_files

    vp_path = find_vanilla_file(van_base, van_gd, p_rel)
    vr_path = find_vanilla_file(van_base, van_gd, r_rel)
    if vp_path is not None:
        vanilla_files.setdefault(p_rel, _digest_file(vp_path, p_rel))
    if vr_path is not None:
        vanilla_files.setdefault(r_rel, _digest_file(vr_path, r_rel))

    file_plans: dict[str, FilePlan] = {}
    unchanged: list[str] = []
    slot_remaps: dict[str, dict[str, int]] = {}

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    # Missing vanilla Person.bin or Reliance.bin when needed
    if (in_a_p or in_b_p) and vp_path is None:
        fp = FilePlan(
            rel_path=p_rel,
            category="person_reliance",
            in_vanilla=False,
            in_a=in_a_p,
            in_b=in_b_p,
            strategy="blocked",
            blocker_count=1,
            items=[_make_blocker_item(p_rel, "原版基线缺少 GameData/Person.bin，无法执行角色合并", seq=_next_seq())],
        )
        file_plans[p_rel] = fp
        if in_a_r or in_b_r:
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(r_rel, "因缺少原版 Person.bin，无法验证角色与支援矩阵联动关系", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps

    if (in_a_r or in_b_r) and vr_path is None:
        fp = FilePlan(
            rel_path=r_rel,
            category="person_reliance",
            in_vanilla=False,
            in_a=in_a_r,
            in_b=in_b_r,
            strategy="blocked",
            blocker_count=1,
            items=[_make_blocker_item(r_rel, "原版基线缺少 GameData/Reliance.bin，无法执行支援矩阵合并", seq=_next_seq())],
        )
        file_plans[r_rel] = fp
        if in_a_p or in_b_p:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=vp_path is not None,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, "因缺少原版 Reliance.bin，无法验证角色与支援矩阵联动关系", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps

    # Read and pre-verify raw bin bytes
    assert vp_path is not None
    van_p_bytes = vp_path.read_bytes()
    a_p_bytes = _mod_disk_path(mod_a_root, a_files, p_rel).read_bytes() if in_a_p else van_p_bytes
    b_p_bytes = _mod_disk_path(mod_b_root, b_files, p_rel).read_bytes() if in_b_p else van_p_bytes

    involve_reliance = in_a_r or in_b_r
    van_r_bytes = vr_path.read_bytes() if vr_path is not None else None
    a_r_bytes = _mod_disk_path(mod_a_root, a_files, r_rel).read_bytes() if in_a_r else van_r_bytes
    b_r_bytes = _mod_disk_path(mod_b_root, b_files, r_rel).read_bytes() if in_b_r else van_r_bytes

    parse_blockers: dict[str, list[MergeItem]] = {p_rel: [], r_rel: []}
    for rel, side, raw in (
        (p_rel, "原版", van_p_bytes),
        (p_rel, "Mod A", a_p_bytes if in_a_p else None),
        (p_rel, "Mod B", b_p_bytes if in_b_p else None),
        (r_rel, "原版", van_r_bytes if involve_reliance else None),
        (r_rel, "Mod A", a_r_bytes if in_a_r else None),
        (r_rel, "Mod B", b_r_bytes if in_b_r else None),
    ):
        if raw is None:
            continue
        try:
            mt.verify_raw_bin_bytes(raw)
            gb.read_bin(raw)
        except Exception as exc:
            parse_blockers[rel].append(
                _make_blocker_item(rel, f"{side} 的 {rel} 解析或二进制校验失败：{exc}", seq=_next_seq())
            )

    if parse_blockers[p_rel] or parse_blockers[r_rel]:
        if in_a_p or in_b_p:
            items_p = parse_blockers[p_rel] or [
                _make_blocker_item(p_rel, "关联文件 Reliance.bin 无法解析，已阻断角色联动合并", seq=_next_seq())
            ]
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=True,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=len(items_p),
                items=items_p,
            )
        if involve_reliance:
            items_r = parse_blockers[r_rel] or [
                _make_blocker_item(r_rel, "关联文件 Person.bin 无法解析，已阻断支援矩阵联动合并", seq=_next_seq())
            ]
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=len(items_r),
                items=items_r,
            )
        return file_plans, unchanged, slot_remaps

    van_p_bf = gb.read_bin(van_p_bytes)
    a_p_bf = gb.read_bin(a_p_bytes)
    b_p_bf = gb.read_bin(b_p_bytes)
    van_r_bf = gb.read_bin(van_r_bytes) if van_r_bytes is not None else None
    a_r_bf = gb.read_bin(a_r_bytes) if (involve_reliance and a_r_bytes is not None) else None
    b_r_bf = gb.read_bin(b_r_bytes) if (involve_reliance and b_r_bytes is not None) else None

    p_changed_a = in_a_p and not _bins_structurally_equal(van_p_bf, a_p_bf)
    p_changed_b = in_b_p and not _bins_structurally_equal(van_p_bf, b_p_bf)
    r_changed_a = in_a_r and van_r_bf is not None and a_r_bf is not None and not _bins_structurally_equal(van_r_bf, a_r_bf)
    r_changed_b = in_b_r and van_r_bf is not None and b_r_bf is not None and not _bins_structurally_equal(van_r_bf, b_r_bf)

    if not (p_changed_a or p_changed_b or r_changed_a or r_changed_b):
        if in_a_p or in_b_p:
            unchanged.append(p_rel)
        if involve_reliance:
            unchanged.append(r_rel)
        return file_plans, unchanged, slot_remaps

    p_events: list[dict[str, Any]] = []
    r_events: list[dict[str, Any]] = []
    try:
        merged_p_bytes, merged_r_bytes, info = ma.merge_person_and_reliance(
            van_p_bytes,
            a_p_bytes,
            b_p_bytes,
            van_r_bytes if involve_reliance else None,
            a_r_bytes if involve_reliance else None,
            b_r_bytes if involve_reliance else None,
            person_events=p_events,
            reliance_events=r_events,
            strict_identity=True,
        )
    except Exception as exc:
        if p_changed_a or p_changed_b:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=True,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, f"角色与支援联合合并失败：{exc}", seq=_next_seq())],
            )
        if r_changed_a or r_changed_b:
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(r_rel, f"角色与支援联合合并失败：{exc}", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps

    slot_remaps = dict(info.get("slot_remaps") or {})
    p_items: list[MergeItem] = []
    r_items: list[MergeItem] = []

    for pid, remap in sorted(slot_remaps.items()):
        p_items.append(
            MergeItem(
                item_id=json.dumps(["remap", p_rel, pid, _next_seq()], ensure_ascii=False, separators=(",", ":")),
                kind="auto",
                rel_path=p_rel,
                table="個人",
                group="",
                row_id=f"key:{pid}",
                row_key=pid,
                row_display=resolver.format_object(pid),
                field="通し番号",
                field_display=resolver.format_field("通し番号"),
                base_val="（新增）",
                a_val=f"槽位 {remap['from']} 已被占用",
                b_val=remap["from"],
                auto_result=remap["to"],
                status="auto_remap",
                status_label=_STATUS_LABELS["auto_remap"],
                reason=f"B 新增角色 {pid} 的通行编号与 A 冲突，自动重排为 {remap['to']}",
            )
        )

    for ev in p_events:
        p_items.append(_event_to_merge_item(p_rel, ev, resolver, _next_seq()))
    for c in info.get("person", {}).get("conflicts", []):
        p_items.append(_conflict_dict_to_merge_item(p_rel, c, resolver, seen_cids, _next_seq()))

    for ev in r_events:
        r_items.append(_event_to_merge_item(r_rel, ev, resolver, _next_seq()))
    for c in info.get("reliance", {}).get("conflicts", []):
        r_items.append(_conflict_dict_to_merge_item(r_rel, c, resolver, seen_cids, _next_seq()))

    person_conflict_fields = {
        (it.row_key, it.field)
        for it in p_items
        if it.kind == "conflict" and it.row_key and it.field
    }
    has_struct_blocker = any(it.kind == "blocker" for it in p_items + r_items)
    if not has_struct_blocker:
        pb_list, rb_list = _check_person_reliance_post_integrity(
            van_p_bf,
            merged_p_bytes,
            van_r_bf,
            merged_r_bytes,
            person_conflict_fields=person_conflict_fields,
        )
        for rkey, reason in pb_list:
            p_items.append(
                _make_blocker_item(
                    p_rel,
                    reason,
                    table="個人",
                    row_key=rkey,
                    row_display=resolver.format_object(rkey),
                    seq=_next_seq(),
                )
            )
        for rkey, reason in rb_list:
            r_items.append(
                _make_blocker_item(
                    r_rel,
                    reason,
                    table="支援一覧",
                    row_key=rkey,
                    row_display=resolver.format_object(rkey),
                    seq=_next_seq(),
                )
            )

    if p_changed_a or p_changed_b or p_items:
        p_auto = sum(1 for it in p_items if it.kind == "auto")
        p_conf = sum(1 for it in p_items if it.kind == "conflict")
        p_blk = sum(1 for it in p_items if it.kind == "blocker")
        if p_blk:
            p_strat = "blocked"
        elif p_changed_a and not p_changed_b:
            p_strat = "copy_a"
        elif p_changed_b and not p_changed_a:
            p_strat = "copy_b"
        else:
            p_strat = "merge_person_reliance"
        notes: list[str] = []
        if slot_remaps:
            notes.append(f"自动重排 {len(slot_remaps)} 个新增角色通行编号")
        file_plans[p_rel] = FilePlan(
            rel_path=p_rel,
            category="person_reliance",
            in_vanilla=True,
            in_a=in_a_p,
            in_b=in_b_p,
            strategy=p_strat,
            auto_count=p_auto,
            conflict_count=p_conf,
            blocker_count=p_blk,
            items=p_items,
            notes=notes,
        )
    elif in_a_p or in_b_p:
        unchanged.append(p_rel)

    if r_changed_a or r_changed_b or r_items:
        r_auto = sum(1 for it in r_items if it.kind == "auto")
        r_conf = sum(1 for it in r_items if it.kind == "conflict")
        r_blk = sum(1 for it in r_items if it.kind == "blocker")
        if r_blk:
            r_strat = "blocked"
        elif r_changed_a and not r_changed_b:
            r_strat = "copy_a"
        elif r_changed_b and not r_changed_a:
            r_strat = "copy_b"
        else:
            r_strat = "merge_person_reliance"
        r_notes: list[str] = []
        dim = info.get("reliance", {}).get("matrix_dim")
        if dim is not None:
            r_notes.append(f"支援矩阵维度：{dim} x {dim}")
        file_plans[r_rel] = FilePlan(
            rel_path=r_rel,
            category="person_reliance",
            in_vanilla=vr_path is not None,
            in_a=in_a_r,
            in_b=in_b_r,
            strategy=r_strat,
            auto_count=r_auto,
            conflict_count=r_conf,
            blocker_count=r_blk,
            items=r_items,
            notes=r_notes,
        )
    elif involve_reliance:
        unchanged.append(r_rel)

    return file_plans, unchanged, slot_remaps


def _analyze_regular_bin(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a single regular `GameData/**/*.bin` file.

    Returns `(file_plan_or_none, is_unchanged)`.
    """
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    in_a = a_path is not None
    in_b = b_path is not None

    if van_path is not None:
        vanilla_files.setdefault(rel_posix, _digest_file(van_path, rel_posix))

    # Special file Data.bin
    if _is_special_data_bin(rel_posix):
        van_bytes = van_path.read_bytes() if van_path is not None else None
        a_bytes = a_path.read_bytes() if a_path is not None else None
        b_bytes = b_path.read_bytes() if b_path is not None else None
        if van_bytes is not None and (a_bytes is None or a_bytes == van_bytes) and (b_bytes is None or b_bytes == van_bytes):
            return None, True
        blk = _make_blocker_item(
            rel_posix,
            f"特殊文件 {rel_posix} 无法由现有数据表解析器安全解析或合并，已阻断导出",
            base_val="原版存在" if van_bytes is not None else "（无）",
            a_val=f"{len(a_bytes)} B" if a_bytes is not None else "沿用原版",
            b_val=f"{len(b_bytes)} B" if b_bytes is not None else "沿用原版",
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="special",
                in_vanilla=van_bytes is not None,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    # New .bin file without vanilla baseline
    if van_path is None:
        a_bytes = a_path.read_bytes() if a_path is not None else None
        b_bytes = b_path.read_bytes() if b_path is not None else None
        if a_bytes is not None and b_bytes is not None and a_bytes != b_bytes:
            blk = _make_blocker_item(
                rel_posix,
                f"无原版基线可对比的新增数据表文件 {rel_posix} 在 A 与 B 中内容不同，无法安全合并",
                base_val="（无原版）",
                a_val=f"{len(a_bytes)} B",
                b_val=f"{len(b_bytes)} B",
                seq=_next_seq(),
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="special",
                    in_vanilla=False,
                    in_a=True,
                    in_b=True,
                    strategy="blocked",
                    blocker_count=1,
                    items=[blk],
                ),
                False,
            )
        chosen_bytes = a_bytes if a_bytes is not None else b_bytes
        assert chosen_bytes is not None
        try:
            mt.verify_raw_bin_bytes(chosen_bytes)
            gb.read_bin(chosen_bytes)
        except Exception as exc:
            blk = _make_blocker_item(
                rel_posix,
                f"无原版基线的新增数据表文件 {rel_posix} 无法安全解析或校验：{exc}",
                base_val="（无原版）",
                a_val=f"{len(a_bytes)} B" if a_bytes is not None else "（无）",
                b_val=f"{len(b_bytes)} B" if b_bytes is not None else "（无）",
                seq=_next_seq(),
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="special",
                    in_vanilla=False,
                    in_a=in_a,
                    in_b=in_b,
                    strategy="blocked",
                    blocker_count=1,
                    items=[blk],
                ),
                False,
            )
        if a_bytes is not None and b_bytes is not None:
            st, strat = "auto_same", "copy_same"
        elif a_bytes is not None:
            st, strat = "auto_a", "copy_a"
        else:
            st, strat = "auto_b", "copy_b"
        item = MergeItem(
            item_id=json.dumps(["newbin", rel_posix, _next_seq()], ensure_ascii=False, separators=(",", ":")),
            kind="auto",
            rel_path=rel_posix,
            table="",
            group="",
            row_id="file:new_bin",
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field="",
            field_display="新增数据表文件",
            base_val="（无原版）",
            a_val=f"新增 ({len(a_bytes)} B)" if a_bytes is not None else "（无）",
            b_val=f"新增 ({len(b_bytes)} B)" if b_bytes is not None else "（无）",
            auto_result=f"保留 ({len(chosen_bytes)} B)",
            status=st,
            status_label=_STATUS_LABELS[st],
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=False,
                in_a=in_a,
                in_b=in_b,
                strategy=strat,
                auto_count=1,
                items=[item],
            ),
            False,
        )

    # Regular .bin with vanilla counterpart
    van_bytes = van_path.read_bytes()
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    blockers: list[MergeItem] = []
    van_bf: gb.BinFile | None = None
    a_bf: gb.BinFile | None = None
    b_bf: gb.BinFile | None = None
    try:
        van_bf = gb.read_bin(van_bytes)
    except Exception as exc:
        blockers.append(_make_blocker_item(rel_posix, f"原版 {rel_posix} 无法解析：{exc}", seq=_next_seq()))
    if a_bytes is not None:
        try:
            mt.verify_raw_bin_bytes(a_bytes)
            a_bf = gb.read_bin(a_bytes)
        except Exception as exc:
            blockers.append(_make_blocker_item(rel_posix, f"Mod A 的 {rel_posix} 无法安全解析或校验：{exc}", seq=_next_seq()))
    if b_bytes is not None:
        try:
            mt.verify_raw_bin_bytes(b_bytes)
            b_bf = gb.read_bin(b_bytes)
        except Exception as exc:
            blockers.append(_make_blocker_item(rel_posix, f"Mod B 的 {rel_posix} 无法安全解析或校验：{exc}", seq=_next_seq()))

    if blockers:
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=len(blockers),
                items=blockers,
            ),
            False,
        )

    assert van_bf is not None
    a_changed = a_bf is not None and not _bins_structurally_equal(van_bf, a_bf)
    b_changed = b_bf is not None and not _bins_structurally_equal(van_bf, b_bf)
    if not a_changed and not b_changed:
        return None, True

    events: list[dict[str, Any]] = []
    try:
        merged_bytes, info = ma.merge_bin_three_way(
            van_bf,
            a_bf if a_bf is not None else van_bf,
            b_bf if b_bf is not None else van_bf,
            events=events,
            strict_identity=True,
        )
    except Exception as exc:
        blk = _make_blocker_item(rel_posix, f"合并 {rel_posix} 失败（结构不兼容或解析异常）：{exc}", seq=_next_seq())
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    items: list[MergeItem] = []
    for ev in events:
        items.append(_event_to_merge_item(rel_posix, ev, resolver, _next_seq()))
    for c in info.get("conflicts", []):
        items.append(_conflict_dict_to_merge_item(rel_posix, c, resolver, seen_cids, _next_seq()))

    # Verify candidate container sanity when no structural blockers already exist
    if not any(it.kind == "blocker" for it in items):
        try:
            mt.verify_raw_bin_bytes(merged_bytes)
        except Exception as exc:
            items.append(_make_blocker_item(rel_posix, f"合并候选二进制校验失败：{exc}", seq=_next_seq()))

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")

    if blk_cnt:
        strat = "blocked"
    elif a_changed and not b_changed:
        strat = "copy_a"
    elif b_changed and not a_changed:
        strat = "copy_b"
    elif a_bytes is not None and b_bytes is not None and a_bytes == b_bytes and conf_cnt == 0:
        strat = "copy_same"
    else:
        strat = "merge_bin"

    return (
        FilePlan(
            rel_path=rel_posix,
            category="bin",
            in_vanilla=True,
            in_a=in_a,
            in_b=in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
        ),
        False,
    )


def _analyze_msbt_file(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a `Msg/<lang>/*.msbt.zst` file at message-label granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    van_bytes = van_path.read_bytes() if van_path is not None else None
    if van_path is not None:
        vanilla_files.setdefault(rel_posix, _digest_file(van_path, rel_posix))
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmm.analyze_msbt_merge(rel_posix, van_bytes, a_bytes, b_bytes)
    if ana.unchanged:
        return None, True

    items: list[MergeItem] = []
    for rec in ana.records:
        row_key = rec.label
        row_disp = rec.label or Path(rel_posix).name
        if rec.kind == "blocker":
            items.append(
                _make_blocker_item(
                    rel_posix,
                    rec.reason,
                    table="MSBT",
                    group=ana.lang,
                    row_key=row_key,
                    row_display=row_disp,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
            )
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(rel_posix, "MSBT", "", row_key, "text")
            if cid in seen_cids:
                items.append(
                    _make_blocker_item(
                        rel_posix,
                        f"检测到无法唯一定位的重复 MSBT 冲突标识：{rel_posix}::{row_key}",
                        table="MSBT",
                        group=ana.lang,
                        row_key=row_key,
                        row_display=row_disp,
                        field_name=rec.field,
                        field_display=rec.field_display,
                        base_val=rec.base_display,
                        a_val=rec.a_display,
                        b_val=rec.b_display,
                        seq=_next_seq(),
                    )
                )
                continue
            seen_cids.add(cid)
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="MSBT",
                    group=ana.lang,
                    row_id=row_key,
                    row_key=row_key,
                    row_display=row_disp,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=(rec.base_blob is None),
                )
            )
            continue

        iid = json.dumps(
            ["msbt_auto", rel_posix, ana.lang, row_key, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="MSBT",
                group=ana.lang,
                row_id=row_key,
                row_key=row_key,
                row_display=row_disp,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=(rec.base_blob is None),
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    return (
        FilePlan(
            rel_path=rel_posix,
            category="msbt",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=list(ana.notes),
        ),
        False,
    )


def _analyze_terrain_file(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool, list[tuple[str, str]]]:
    """Analyze a `GameData/Terrains/*.txt` file at coordinate/layer granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    van_bytes = van_path.read_bytes() if van_path is not None else None
    if van_path is not None:
        vanilla_files.setdefault(rel_posix, _digest_file(van_path, rel_posix))
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmt.analyze_terrain_merge(
        rel_posix,
        van_bytes,
        a_bytes,
        b_bytes,
        tid_zh_lookup=resolver.resolve_terrain_zh,
    )
    if ana.unchanged:
        return None, True, []

    items: list[MergeItem] = []
    for rec in ana.records:
        if rec.kind == "blocker":
            items.append(
                _make_blocker_item(
                    rel_posix,
                    rec.reason,
                    table="地形",
                    group=rec.scope_display,
                    row_key=rec.row_key,
                    row_display=rec.row_display or Path(rel_posix).name,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
            )
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Terrain",
                rec.scope_group_key,
                rec.row_id,
                rec.field,
            )
            if cid in seen_cids:
                items.append(
                    _make_blocker_item(
                        rel_posix,
                        f"检测到无法唯一定位的重复地形冲突标识：{rel_posix}::{rec.scope_group_key}::{rec.row_id}::{rec.field}",
                        table="地形",
                        group=rec.scope_display,
                        row_key=rec.row_key,
                        row_display=rec.row_display,
                        field_name=rec.field,
                        field_display=rec.field_display,
                        base_val=rec.base_display,
                        a_val=rec.a_display,
                        b_val=rec.b_display,
                        seq=_next_seq(),
                    )
                )
                continue
            seen_cids.add(cid)
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="地形",
                    group=rec.scope_display,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                )
            )
            continue

        iid = json.dumps(
            ["terrain_auto", rel_posix, rec.scope_group_key, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="地形",
                group=rec.scope_display,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=rec.row_display,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    return (
        FilePlan(
            rel_path=rel_posix,
            category="terrain",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=list(ana.notes),
        ),
        False,
        list(ana.introduced_preview_tids),
    )


def _analyze_face_file(
    rel_posix: str,
    base_rec: FaceBaselineRecord,
    a_path: Path | None,
    b_path: Path | None,
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a `Layout/Textures/Face{,0,1,2,3}.arc.zst` archive at per-texture granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    pack_stem = mmf.face_pack_stem(rel_posix)
    if base_rec.tier == "error":
        blk = _make_blocker_item(
            rel_posix,
            base_rec.error or f"解析 {rel_posix} 原版基线来源失败",
            table="头像",
            group=pack_stem,
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field_name="texture",
            field_display="头像基线",
            base_val=base_rec.source_label,
            a_val="Mod A 头像包" if a_path is not None else mmf.FACE_ABSENT_SIDE_DISPLAY,
            b_val="Mod B 头像包" if b_path is not None else mmf.FACE_ABSENT_SIDE_DISPLAY,
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="face",
                in_vanilla=base_rec.exists,
                in_a=a_path is not None,
                in_b=b_path is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
                notes=[f"基线来源：{base_rec.source_label}"],
            ),
            False,
        )

    van_bytes = base_rec.resolved_path.read_bytes() if (base_rec.exists and base_rec.resolved_path is not None) else None
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmf.analyze_face_merge(
        rel_posix,
        van_bytes,
        a_bytes,
        b_bytes,
        fid_zh_lookup=resolver.resolve_face_fid_zh,
    )
    if ana.unchanged:
        return None, True

    items: list[MergeItem] = []
    for rec in ana.records:
        fmeta: dict[str, Any] = {
            "sarc_entry": rec.sarc_entry,
            "texture_name": rec.texture_name,
            "pack_stem": pack_stem,
            "base_summary": rec.base_summary,
            "a_summary": rec.a_summary,
            "b_summary": rec.b_summary,
            "diff_attrs": rec.diff_attrs,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
        }
        if rec.kind == "blocker":
            blk = _make_blocker_item(
                rel_posix,
                rec.reason,
                table="头像",
                group=pack_stem,
                row_key=rec.row_key,
                row_display=rec.row_display or Path(rel_posix).name,
                field_name=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                seq=_next_seq(),
            )
            blk.face_meta = fmeta
            items.append(blk)
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Face",
                rec.sarc_entry,
                rec.texture_name,
                "texture",
            )
            if cid in seen_cids:
                blk = _make_blocker_item(
                    rel_posix,
                    f"检测到无法唯一定位的重复头像冲突标识：{rel_posix}::{rec.sarc_entry}::{rec.texture_name}",
                    table="头像",
                    group=pack_stem,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
                blk.face_meta = fmeta
                items.append(blk)
                continue
            seen_cids.add(cid)
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="头像",
                    group=pack_stem,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                    face_meta=fmeta,
                )
            )
            continue

        iid = json.dumps(
            ["face_auto", rel_posix, rec.sarc_entry, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="头像",
                group=pack_stem,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=rec.row_display,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
                face_meta=fmeta,
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    notes = [f"基线来源：{base_rec.source_label}", *ana.notes]
    return (
        FilePlan(
            rel_path=rel_posix,
            category="face",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=notes,
        ),
        False,
    )


def _analyze_resource_file(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a non-table RomFS resource file (MSBT, terrain, textures, portraits, etc.)."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    van_bytes = van_path.read_bytes() if van_path is not None else None
    if van_path is not None:
        vanilla_files.setdefault(rel_posix, _digest_file(van_path, rel_posix))
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    in_van = van_bytes is not None
    in_a = a_bytes is not None
    in_b = b_bytes is not None

    def _size_lbl(data: bytes | None, absent_lbl: str) -> str:
        if data is None:
            return absent_lbl
        sha_short = hashlib.sha256(data).hexdigest()[:8]
        return f"{len(data)} B ({sha_short})"

    absent_mod = "沿用原版" if in_van else "（无）"

    if in_a and not in_b:
        if in_van and a_bytes == van_bytes:
            return None, True
        status, strat, res_lbl = "auto_a", "copy_a", "保留 A 资源"
    elif in_b and not in_a:
        if in_van and b_bytes == van_bytes:
            return None, True
        status, strat, res_lbl = "auto_b", "copy_b", "保留 B 资源"
    elif a_bytes == b_bytes:
        if in_van and a_bytes == van_bytes:
            return None, True
        status, strat, res_lbl = "auto_same", "copy_same", "两侧一致，保留一份"
    else:
        # Both A and B present with different bytes
        if in_van and a_bytes == van_bytes:
            status, strat, res_lbl = "auto_b", "copy_b", "A 与原版相同，采用 B"
        elif in_van and b_bytes == van_bytes:
            status, strat, res_lbl = "auto_a", "copy_a", "B 与原版相同，采用 A"
        else:
            reason = (
                f"非表资源 {rel_posix} 在 A 与 B 中内容不同"
                + ("（且均不同于原版）" if in_van else "（且无原版可比）")
                + "，首版不支持自动合并非表资源，已阻断导出"
            )
            blk = _make_blocker_item(
                rel_posix,
                reason,
                row_key=Path(rel_posix).name,
                row_display=Path(rel_posix).name,
                field_display="非表资源",
                base_val=_size_lbl(van_bytes, "（无原版）"),
                a_val=_size_lbl(a_bytes, absent_mod),
                b_val=_size_lbl(b_bytes, absent_mod),
                seq=_next_seq(),
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="resource",
                    in_vanilla=in_van,
                    in_a=True,
                    in_b=True,
                    strategy="blocked",
                    blocker_count=1,
                    items=[blk],
                ),
                False,
            )

    item = MergeItem(
        item_id=json.dumps(["res", rel_posix, _next_seq()], ensure_ascii=False, separators=(",", ":")),
        kind="auto",
        rel_path=rel_posix,
        table="",
        group="",
        row_id="resource",
        row_key=Path(rel_posix).name,
        row_display=Path(rel_posix).name,
        field="",
        field_display="非表资源",
        base_val=_size_lbl(van_bytes, "（无原版）"),
        a_val=_size_lbl(a_bytes, absent_mod),
        b_val=_size_lbl(b_bytes, absent_mod),
        auto_result=res_lbl,
        status=status,
        status_label=_STATUS_LABELS[status],
    )
    return (
        FilePlan(
            rel_path=rel_posix,
            category="resource",
            in_vanilla=in_van,
            in_a=in_a,
            in_b=in_b,
            strategy=strat,
            auto_count=1,
            items=[item],
        ),
        False,
    )


def _aggregate_unknown_tid_warnings(
    entries: list[tuple[str, str, str]],
    *,
    verb: str,
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """Aggregate unrecognized terrain TID warnings by `(rel_path, tid)` while preserving every coordinate detail."""
    grouped: dict[tuple[str, str], list[str]] = {}
    seen_per_key: dict[tuple[str, str], set[str]] = {}
    for rel_p, loc_s, tid in entries:
        key = (rel_p, tid)
        seen = seen_per_key.setdefault(key, set())
        if loc_s in seen:
            continue
        seen.add(loc_s)
        grouped.setdefault(key, []).append(loc_s)

    summaries: list[str] = []
    details: list[str] = []
    by_file: dict[str, list[str]] = {}
    for (rel_p, tid), locs in sorted(grouped.items()):
        cnt = len(locs)
        if cnt == 1:
            msg = f"{rel_p} [{locs[0]}] {verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}"
        else:
            sample = "、".join(locs[:3])
            more = " 等" if cnt > 3 else ""
            msg = (
                f"{rel_p} 共有 {cnt} 处坐标{verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}"
                f"（示例：{sample}{more}）"
            )
        summaries.append(msg)
        by_file.setdefault(rel_p, []).append(msg)
        for loc_s in locs:
            details.append(f"{rel_p} [{loc_s}] {verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}")
    return summaries, details, by_file


def analyze_merge(
    vanilla: Path,
    mod_a: Path,
    mod_b: Path,
    *,
    romfs_root: Path | None = None,
) -> MergePlan:
    """Perform pure read-only 3-way analysis of two plain RomFS Mods against vanilla.

    Never writes to disk and never requires an export target path.
    Convention: Mod A = `incoming`, Mod B = `ours`, vanilla = `base`.
    """
    van_raw = Path(vanilla)
    van_base, van_gd = resolve_and_validate_vanilla(van_raw)
    mod_a_raw = Path(mod_a)
    mod_b_raw = Path(mod_b)
    mod_a_root = resolve_and_validate_mod_input(mod_a_raw, "Mod A", van_base, van_gd)
    mod_b_root = resolve_and_validate_mod_input(mod_b_raw, "Mod B", van_base, van_gd)

    romfs_path: Path | None = Path(romfs_root) if romfs_root is not None else None
    if romfs_path is not None:
        if romfs_path.is_symlink():
            raise MergeInputError(f"只读 RomFS 目录不能是符号链接：{romfs_path}")
        if not romfs_path.exists() or not romfs_path.is_dir():
            raise MergeInputError(f"只读 RomFS 目录不存在或不是目录：{romfs_path}")
        for mlbl, mroot in (("Mod A", mod_a_root), ("Mod B", mod_b_root)):
            if _paths_overlap(romfs_path, mroot):
                raise MergeInputError(
                    f"只读 RomFS 目录不能与源 {mlbl} 目录重叠或混用：{romfs_path} <-> {mroot}"
                )

    a_raw_files, a_scan_issues = _scan_mod_root(mod_a_root, "Mod A")
    b_raw_files, b_scan_issues = _scan_mod_root(mod_b_root, "Mod B")

    van_index = _VanillaPathIndex(van_base, van_gd)
    resolver = MergeNameResolver(van_base, van_gd)
    vanilla_files: dict[str, FileDigest] = {}
    face_baseline_records: dict[str, FaceBaselineRecord] = {}
    file_plans: dict[str, FilePlan] = {}
    unchanged_files: list[str] = []
    seen_cids: set[str] = set()
    seq_box = [0]

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    # Record scan-level issues (symlinks, read failures, within-mod case collisions) as blockers
    for rel_posix, reason in a_scan_issues + b_scan_issues:
        blk = _make_blocker_item(rel_posix, reason, seq=_next_seq())
        fp = file_plans.get(rel_posix)
        if fp is None:
            file_plans[rel_posix] = FilePlan(
                rel_path=rel_posix,
                category="special",
                in_vanilla=find_vanilla_file(van_base, van_gd, rel_posix, van_index=van_index) is not None,
                in_a=rel_posix in a_raw_files,
                in_b=rel_posix in b_raw_files,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
        else:
            fp.items.append(blk)
            fp.blocker_count += 1
            fp.strategy = "blocked"

    # Build canonicalized file maps & case-insensitive union across A and B
    a_by_low = {rel.lower(): dig for rel, dig in a_raw_files.items()}
    b_by_low = {rel.lower(): dig for rel, dig in b_raw_files.items()}
    all_low_keys = sorted(set(a_by_low) | set(b_by_low))
    a_files: dict[str, FileDigest] = {}
    b_files: dict[str, FileDigest] = {}
    cross_case_blocked: set[str] = set()
    union_rels: list[str] = []

    for lkey in all_low_keys:
        da = a_by_low.get(lkey)
        db = b_by_low.get(lkey)
        sample_rel = da.rel_path if da is not None else db.rel_path  # type: ignore[union-attr]
        if mmf.is_face_arc_rel_path(sample_rel):
            canon_rel = mmf.canonical_face_arc_rel(sample_rel)
            if da is not None:
                a_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
                )
            if db is not None:
                b_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
                )
            if canon_rel not in file_plans:
                union_rels.append(canon_rel)
            continue

        van_canon, _van_p, ambig_err = van_index.resolve(sample_rel)

        if ambig_err is not None:
            cross_case_blocked.add(lkey)
            blk = _make_blocker_item(
                sample_rel,
                ambig_err,
                a_val=da.rel_path if da else None,
                b_val=db.rel_path if db else None,
                seq=_next_seq(),
            )
            file_plans[sample_rel] = FilePlan(
                rel_path=sample_rel,
                category="special",
                in_vanilla=True,
                in_a=da is not None,
                in_b=db is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
            if da is not None:
                a_files[da.rel_path] = da
            if db is not None:
                b_files[db.rel_path] = db
            continue

        if van_canon is not None:
            canon_rel = van_canon
            if da is not None:
                a_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
                )
            if db is not None:
                b_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
                )
            if canon_rel not in file_plans:
                union_rels.append(canon_rel)
            continue

        # No vanilla match: if both sides present with differing casing, block as cross-mod case collision
        if da is not None and db is not None and da.rel_path != db.rel_path:
            cross_case_blocked.add(lkey)
            blk = _make_blocker_item(
                da.rel_path,
                f"检测到跨 Mod 大小写冲突路径：Mod A 的 {da.rel_path!r} 与 Mod B 的 {db.rel_path!r}",
                a_val=da.rel_path,
                b_val=db.rel_path,
                seq=_next_seq(),
            )
            file_plans[da.rel_path] = FilePlan(
                rel_path=da.rel_path,
                category="special",
                in_vanilla=False,
                in_a=True,
                in_b=True,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
            a_files[da.rel_path] = da
            b_files[db.rel_path] = db
            continue

        canon_rel = _normalize_new_romfs_rel(sample_rel)
        if da is not None:
            a_files[canon_rel] = FileDigest(
                rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
            )
        if db is not None:
            b_files[canon_rel] = FileDigest(
                rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
            )
        if canon_rel not in file_plans:
            union_rels.append(canon_rel)

    # Record companion vanilla bin digests needed for standalone reference checks in Phase 2
    for comp in (
        "GameData/Skill.bin",
        "GameData/Skill_P0.bin",
        "GameData/Skill_P1.bin",
        "GameData/Item.bin",
        "GameData/Item_P0.bin",
        "GameData/Item_P1.bin",
        "GameData/Job.bin",
        "GameData/Person.bin",
        "GameData/Reliance.bin",
        "GameData/Legion.bin",
        "GameData/Growth.bin",
        "GameData/Costume.bin",
        "GameData/Terrain.bin",
    ):
        van_canon, vp_idx, ambig = van_index.resolve(comp)
        vp = vp_idx if (ambig is None and vp_idx is not None and vp_idx.is_file()) else find_vanilla_file(
            van_base, van_gd, comp, van_index=van_index
        )
        if vp is not None:
            canon_key = van_canon or comp
            vanilla_files.setdefault(canon_key, _digest_file(vp, canon_key))

    handled: set[str] = set()
    slot_remaps: dict[str, dict[str, int]] = {}

    # Coordinated Person.bin + Reliance.bin analysis
    p_rel = "GameData/Person.bin"
    r_rel = "GameData/Reliance.bin"
    if (p_rel in union_rels or r_rel in union_rels) and (
        p_rel.lower() not in cross_case_blocked and r_rel.lower() not in cross_case_blocked
    ):
        pr_plans, pr_unchanged, slot_remaps = _analyze_person_and_reliance(
            van_base,
            van_gd,
            mod_a_root,
            mod_b_root,
            a_files,
            b_files,
            vanilla_files,
            resolver,
            seen_cids,
            seq_box,
        )
        file_plans.update(pr_plans)
        unchanged_files.extend(pr_unchanged)
        if p_rel in union_rels:
            handled.add(p_rel)
        if r_rel in union_rels:
            handled.add(r_rel)

    # All remaining files in sorted canonical order
    terrain_preview_introduced: list[tuple[str, str, str]] = []
    for rel_posix in sorted(union_rels):
        if rel_posix in handled:
            continue
        van_path = find_vanilla_file(van_base, van_gd, rel_posix, van_index=van_index)
        a_path = _mod_disk_path(mod_a_root, a_files, rel_posix) if rel_posix in a_files else None
        b_path = _mod_disk_path(mod_b_root, b_files, rel_posix) if rel_posix in b_files else None

        if _is_gamedata_bin(rel_posix):
            fp, is_unch = _analyze_regular_bin(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                resolver,
                seen_cids,
                seq_box,
            )
        elif mmm.is_msbt_rel_path(rel_posix):
            fp, is_unch = _analyze_msbt_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                seen_cids,
                seq_box,
            )
        elif mmt.is_terrain_rel_path(rel_posix):
            fp, is_unch, intro_tids = _analyze_terrain_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                resolver,
                seen_cids,
                seq_box,
            )
            for loc_str, tid in intro_tids:
                terrain_preview_introduced.append((rel_posix, loc_str, tid))
        elif mmf.is_face_arc_rel_path(rel_posix):
            base_rec = resolve_face_baseline_pack(
                rel_posix,
                van_base,
                van_gd,
                romfs_path,
                vanilla_raw=van_raw,
                mod_a_root=mod_a_root,
                mod_b_root=mod_b_root,
                mod_a_disk_path=a_path,
                mod_b_disk_path=b_path,
            )
            face_baseline_records[rel_posix] = base_rec
            fp, is_unch = _analyze_face_file(
                rel_posix,
                base_rec,
                a_path,
                b_path,
                resolver,
                seen_cids,
                seq_box,
            )
        else:
            fp, is_unch = _analyze_resource_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                seq_box,
            )
        if is_unch:
            unchanged_files.append(rel_posix)
        elif fp is not None:
            file_plans[rel_posix] = fp

    sorted_files = dict(sorted(file_plans.items(), key=lambda kv: kv[0]))
    all_items: list[MergeItem] = []
    conflicts_map: dict[str, MergeItem] = {}
    blockers_list: list[MergeItem] = []
    for fp in sorted_files.values():
        for it in fp.items:
            all_items.append(it)
            if it.kind == "conflict" and it.conflict_id is not None:
                conflicts_map[it.conflict_id] = it
            elif it.kind == "blocker":
                blockers_list.append(it)

    baseline_notices = [
        "源 Mod A 与 Mod B 未提供游戏版本清单，工具未验证二者与原版基线的版本一致性；请确认二者均基于当前选定的原版基线。"
    ]
    if face_baseline_records:
        src_parts = [
            f"{mmf.face_pack_stem(rel)}={rec.source_label}"
            for rel, rec in sorted(face_baseline_records.items())
        ]
        baseline_notices.append("头像包原版来源：" + "；".join(src_parts))
    warnings: list[str] = []
    warning_details: list[str] = []
    if msb.same_fs_entry(mod_a_root, mod_b_root):
        warnings.append("Mod A 与 Mod B 指向同一目录，所有差异项将按两侧一致处理。")
    if not a_files and not b_files:
        warnings.append("Mod A 与 Mod B 均未包含可合并的有效文件。")

    if terrain_preview_introduced:
        known_tids: set[str] | None = None
        a_tbin_key = next((k for k in a_files if k.lower() == "gamedata/terrain.bin"), None)
        b_tbin_key = next((k for k in b_files if k.lower() == "gamedata/terrain.bin"), None)
        for cand_p in (
            find_vanilla_file(van_base, van_gd, "GameData/Terrain.bin", van_index=van_index),
            _mod_disk_path(mod_a_root, a_files, a_tbin_key) if a_tbin_key is not None else None,
            _mod_disk_path(mod_b_root, b_files, b_tbin_key) if b_tbin_key is not None else None,
        ):
            if cand_p is None or not cand_p.is_file():
                continue
            try:
                t_tbl = gb.read_bin(cand_p).table("地形属性")
            except Exception:
                continue
            if t_tbl is not None:
                if known_tids is None:
                    known_tids = set()
                known_tids.update(r.key for r in t_tbl.rows if r.key)
        if known_tids is not None:
            unk_entries = [
                (rel_p, loc_s, tid)
                for rel_p, loc_s, tid in terrain_preview_introduced
                if tid not in known_tids
            ]
            agg_warns, det_warns, by_file = _aggregate_unknown_tid_warnings(unk_entries, verb="引入了")
            warnings.extend(agg_warns)
            warning_details.extend(det_warns)
            for rel_p, f_warns in by_file.items():
                if rel_p in sorted_files:
                    sorted_files[rel_p].notes.extend(f_warns)

    # Track all vanilla terrain files in input digests when Terrain.bin is modified in this batch
    track_vanilla_terrains = any(k.lower() == "gamedata/terrain.bin" for k in sorted_files)
    vanilla_terrain_rels: list[str] = []
    vanilla_terrain_scan_errors: list[str] = []
    if track_vanilla_terrains:
        vanilla_terrain_scan_errors = van_index.terrain_scan_issues()
        for t_rel, t_path in van_index.iter_matching(mmt.is_terrain_rel_path):
            vanilla_terrain_rels.append(t_rel)
            if t_rel not in vanilla_files:
                try:
                    vanilla_files[t_rel] = _digest_file(t_path, t_rel)
                except OSError:
                    vanilla_files[t_rel] = FileDigest(
                        rel_path=t_rel, size=-1, sha256="__READ_ERROR__", disk_rel=t_rel
                    )

    return MergePlan(
        vanilla_root=van_base,
        vanilla_gamedata=van_gd,
        mod_a_raw=mod_a_raw,
        mod_a_root=mod_a_root,
        mod_b_raw=mod_b_raw,
        mod_b_root=mod_b_root,
        romfs_root=romfs_path,
        mod_a_files=a_files,
        mod_b_files=b_files,
        vanilla_files=vanilla_files,
        files=sorted_files,
        unchanged_files=sorted(unchanged_files),
        items=all_items,
        conflicts=conflicts_map,
        blockers=blockers_list,
        baseline_notices=baseline_notices,
        baseline_version_verified=False,
        warnings=warnings,
        warning_details=warning_details,
        person_slot_remaps=slot_remaps,
        track_vanilla_terrains=track_vanilla_terrains,
        vanilla_terrain_rels=tuple(vanilla_terrain_rels),
        vanilla_terrain_scan_errors=tuple(vanilla_terrain_scan_errors),
        face_baseline_records=face_baseline_records,
        vanilla_raw=van_raw,
    )


# ---------------------------------------------------------------------------
# Phase 2: Export Path Protection, Standalone Validation & Atomic Delivery
# ---------------------------------------------------------------------------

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
    for base_dir in _vanilla_face_candidate_roots(van_base, van_gd, vanilla_raw):
        for sub in ("CNzh", "JPja", "Msg", "Layout", "UI"):
            cand = base_dir / sub
            if cand.is_dir():
                roots.append(cand)
    if face_baseline_records:
        for rec in face_baseline_records.values():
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
        for base_dir in _vanilla_face_candidate_roots(
            plan.vanilla_root, plan.vanilla_gamedata, plan.vanilla_raw
        ):
            for sub in ("CNzh", "JPja", "Msg", "Layout", "UI"):
                bdir = base_dir / sub
                if bdir.is_dir() and _paths_overlap(cand, bdir):
                    raise MergePathError(f"导出目录不能与原版基线子目录重叠：{cand} <-> {bdir}")
        for rec in plan.face_baseline_records.values():
            if rec.exists and rec.resolved_path is not None:
                face_dir = rec.resolved_path.parent
                if _paths_overlap(cand, face_dir):
                    raise MergePathError(
                        f"导出目录不能与已解析的原版头像资源目录重叠：{cand} <-> {face_dir}"
                    )
                if face_dir.name.lower() == "textures" and face_dir.parent.name.lower() == "layout":
                    if _paths_overlap(cand, face_dir.parent):
                        raise MergePathError(
                            f"导出目录不能与已解析的原版头像资源目录重叠：{cand} <-> {face_dir.parent}"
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
        if _paths_overlap(raw_dir, src_root) or _paths_overlap(out_romfs, src_root):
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


class _MergedLayeredView:
    """Session-free layered view resolving `GameData/*.bin` in priority order: merged > vanilla."""

    def __init__(
        self,
        van_base: Path,
        van_gd: Path,
        final_bins: dict[str, gb.BinFile],
        *,
        van_index: _VanillaPathIndex | None = None,
        preloaded_vanilla_bins: dict[str, gb.BinFile] | None = None,
    ) -> None:
        self.van_base = van_base
        self.van_gd = van_gd
        self.final_bins = final_bins
        self._final_by_low: dict[str, gb.BinFile] = {k.lower(): v for k, v in final_bins.items()}
        self._van_index = van_index if van_index is not None else _VanillaPathIndex(van_base, van_gd)
        self._van_cache: dict[str, gb.BinFile | None] = {}
        if preloaded_vanilla_bins:
            for k, bf in preloaded_vanilla_bins.items():
                low = k.lower()
                if low.startswith("gamedata/"):
                    self._van_cache[low[len("gamedata/"):]] = bf
                else:
                    self._van_cache[low] = bf

    def resolve_vanilla_bin(self, gd_rel: str) -> gb.BinFile | None:
        key = gd_rel.lower()
        if key not in self._van_cache:
            vp = find_vanilla_file(self.van_base, self.van_gd, f"GameData/{gd_rel}", van_index=self._van_index)
            if vp is not None and vp.is_file():
                try:
                    self._van_cache[key] = gb.read_bin(vp)
                except Exception:
                    self._van_cache[key] = None
            else:
                self._van_cache[key] = None
        return self._van_cache[key]

    def resolve_vanilla_bin_strict(self, gd_rel: str) -> gb.BinFile | None:
        """Strictly load vanilla `GameData/<gd_rel>`: returns None only if absent, raises on read/parse error."""
        key = gd_rel.lower()
        if key in self._van_cache and self._van_cache[key] is not None:
            return self._van_cache[key]
        vp = find_vanilla_file(self.van_base, self.van_gd, f"GameData/{gd_rel}", van_index=self._van_index)
        if vp is None:
            return None
        try:
            bf = gb.read_bin(vp)
        except Exception as exc:
            raise MergeValidationError(
                f"校验阶段读取或解析原版 GameData/{gd_rel} 失败，无法确认定义是否被删除：{exc}"
            ) from exc
        self._van_cache[key] = bf
        return bf

    def resolve_final_bin(self, gd_rel: str) -> gb.BinFile | None:
        rel_low = f"gamedata/{gd_rel}".lower()
        if rel_low in self._final_by_low:
            return self._final_by_low[rel_low]
        return self.resolve_vanilla_bin(gd_rel)

    def resolve_table_ids(
        self,
        filenames: tuple[str, ...],
        table_name: str,
        *,
        vanilla_only: bool = False,
    ) -> set[str] | None:
        ids: set[str] = set()
        found = False
        for fn in filenames:
            bf = self.resolve_vanilla_bin(fn) if vanilla_only else self.resolve_final_bin(fn)
            if bf is None:
                continue
            found = True
            tbl = bf.table(table_name)
            if tbl is not None:
                ids.update(r.key for r in tbl.rows if r.key)
        return ids if found else None


def _iter_skill_ref_tuples(bf: gb.BinFile, fname: str) -> list[tuple[str, str, str]]:
    """Return `[(object_label, field_name, sid), ...]` for every non-sentinel skill reference in `bf`."""
    out: list[tuple[str, str, str]] = []
    sentinels = mgs._SKILL_SENTINELS

    def _add(obj: str, fld: str, val: Any, *, self_key: str = "") -> None:
        if isinstance(val, str):
            if val and val not in sentinels and val != self_key:
                out.append((obj, fld, val))
        elif isinstance(val, (list, tuple)):
            for elem in val:
                _add(obj, fld, elem, self_key=self_key)

    if fname == "Item.bin":
        tbl = bf.table("アイテム")
        if tbl is not None:
            for idx, r in enumerate(tbl.rows):
                obj = f"アイテム/{r.key or f'#{idx}'}"
                _add(obj, "使用スキル", r.values.get("使用スキル"))
                for fld in ("装備スキル", "所持スキル", "付与スキル", "解除スキル", "必要スキル", "禁止スキル"):
                    _add(obj, fld, r.values.get(fld))
    elif fname == "Legion.bin":
        tbl = bf.table("軍団兵")
        if tbl is not None:
            for idx, r in enumerate(tbl.rows):
                obj = f"軍団兵/{r.key or f'#{idx}'}"
                _add(obj, "計略", r.values.get("計略"))
                _add(obj, "追加スキル", r.values.get("追加スキル"))
    elif fname == "Person.bin":
        tbl = bf.table("個人")
        if tbl is not None:
            for idx, r in enumerate(tbl.rows):
                obj = f"個人/{r.key or f'#{idx}'}"
                for fld in ("強制スキル", "除外スキル", "強制戦技", "除外戦技"):
                    _add(obj, fld, r.values.get(fld))
        dtbl = bf.table("難易度差分")
        if dtbl is not None:
            for idx, r in enumerate(dtbl.rows):
                obj = f"難易度差分/{r.key or f'#{idx}'}"
                for fld in ("初期スキル", "潜在スキル", "初期スキル#2", "潜在スキル#2", "初期スキル#3", "潜在スキル#3"):
                    _add(obj, fld, r.values.get(fld))
    elif fname == "Growth.bin":
        ltbl = bf.table("技能習得")
        if ltbl is not None:
            if ltbl.kind == 2:
                for grp in ltbl.groups:
                    for idx, r in enumerate(grp.rows):
                        _add(f"技能習得/{grp.name}[#{idx}]", "スキル", r.values.get("スキル"))
            else:
                for idx, r in enumerate(ltbl.rows):
                    _add(f"技能習得/{r.key or f'#{idx}'}", "スキル", r.values.get("スキル"))
    elif fname == "Costume.bin":
        ctbl = bf.table("衣装制限")
        if ctbl is not None:
            for idx, r in enumerate(ctbl.rows):
                _add(f"衣装制限/{r.key or f'#{idx}'}", "禁止スキル", r.values.get("禁止スキル"))
    elif fname == "Skill.bin":
        stbl = bf.table("スキル")
        if stbl is not None:
            for idx, r in enumerate(stbl.rows):
                obj = f"スキル/{r.key or f'#{idx}'}"
                for fld in (
                    "同時習得スキル",
                    "付与効果スキル",
                    "必要スキル",
                    "無効スキル",
                    "必要スキル#2",
                    "無効スキル#2",
                    "強化スキル",
                    "バーストスキル",
                    "耐性スキル",
                    "増強無効化",
                    "継続行動条件",
                    "配置条件",
                ):
                    _add(obj, fld, r.values.get(fld), self_key=r.key)
        btbl = bf.table("加護")
        if btbl is not None:
            for idx, r in enumerate(btbl.rows):
                obj = f"加護/{r.key or f'#{idx}'}"
                for fld in ("レベル１", "レベル２", "レベル３"):
                    _add(obj, fld, r.values.get(fld))
    return out


def _validate_job_bin_standalone(
    cand_bf: gb.BinFile,
    van_bf: gb.BinFile | None,
    *,
    final_sids: set[str] | None,
    van_sids: set[str] | None,
    final_iids: set[str] | None,
    van_iids: set[str] | None,
    final_pids: set[str] | None,
    van_pids: set[str] | None,
) -> tuple[list[str], list[str]]:
    """Standalone session-free Job.bin structural and reference validation."""
    errors: list[str] = []
    warnings: list[str] = []
    rel = "GameData/Job.bin"

    jt = cand_bf.table("兵種")
    if jt is None:
        return [f"{rel}: 缺少 '兵種' 表，无法验证结构"], warnings
    van_jt = van_bf.table("兵種") if van_bf is not None else None
    van_jmap = {r.key: r for r in van_jt.rows if r.key} if van_jt is not None else {}

    seen_jids: set[str] = set()
    valid_jids: set[str] = set()
    for idx, r in enumerate(jt.rows):
        if not r.key:
            errors.append(f"{rel} [兵種/#{idx}] 缺少兵种 JID")
        elif r.key in seen_jids:
            errors.append(f"{rel} [兵種/{r.key}] 存在重复兵种 JID: {r.key}")
        else:
            seen_jids.add(r.key)
            valid_jids.add(r.key)
    van_jids = {r.key for r in van_jt.rows if r.key} if van_jt is not None else set()

    rt = cand_bf.table("乗り物")
    van_rt = van_bf.table("乗り物") if van_bf is not None else None
    valid_rids = {r.key for r in rt.rows if r.key} if rt is not None else set()
    van_rids = {r.key for r in van_rt.rows if r.key} if van_rt is not None else set()

    st = cand_bf.table("支援効果")
    van_st = van_bf.table("支援効果") if van_bf is not None else None
    valid_supports: set[str] = set()
    van_supports = {g.name for g in van_st.groups if g.name} if van_st is not None else set()
    if st is not None:
        lo16, hi16 = jc.SCALAR_TYPE_BOUNDS["s16"]
        for gi, g in enumerate(st.groups):
            if not g.name:
                errors.append(f"{rel} [支援効果/#{gi}] 分组名称为空")
                continue
            if g.name in valid_supports:
                errors.append(f"{rel} [支援効果/{g.name}] 存在重复分组名称")
            valid_supports.add(g.name)
            if g.name == jc.SUPPORT_EMPTY_GROUP:
                if len(g.rows) != 0:
                    errors.append(f"{rel} [支援効果/{g.name}] 空占位分组应为 0 行，实际 {len(g.rows)} 行")
            elif len(g.rows) != len(jc.SUPPORT_STAGE_LABELS):
                errors.append(
                    f"{rel} [支援効果/{g.name}] 应固定为 {len(jc.SUPPORT_STAGE_LABELS)} 个阶段行，实际 {len(g.rows)} 行"
                )
            for ri, sr in enumerate(g.rows):
                for sk, _szh in jc.SUPPORT_STAT_FIELDS:
                    sv = sr.values.get(sk, 0)
                    if isinstance(sv, bool) or not isinstance(sv, int) or sv < lo16 or sv > hi16:
                        errors.append(f"{rel} [支援効果/{g.name}[Lv{ri}]] 字段「{sk}」值 {sv!r} 超出 s16 范围")

    def _check_ref(
        obj_lbl: str,
        van_row: gb.Row | None,
        field_name: str,
        token: str,
        kind_lbl: str,
        valid_set: set[str] | None,
        van_valid_set: set[str] | None,
        sentinels: frozenset[str] = frozenset({""}),
    ) -> None:
        if not token or token in sentinels or valid_set is None:
            return
        if token in valid_set:
            return
        was_in_van = False
        if van_row is not None:
            vv = van_row.values.get(field_name)
            if isinstance(vv, list):
                was_in_van = token in vv
            else:
                was_in_van = str(vv or "") == token
        was_valid_in_van = bool(van_valid_set is not None and token in van_valid_set)
        if was_in_van and not was_valid_in_van:
            warnings.append(f"[原版原有] {rel} [{obj_lbl}] 字段「{field_name}」缺少{kind_lbl} {token}")
            return
        errors.append(f"{rel} [{obj_lbl}] 字段「{field_name}」引用了不存在的{kind_lbl}：{token}")

    for r in jt.rows:
        if not r.key:
            continue
        vr = van_jmap.get(r.key)
        obj_lbl = f"兵種/{r.key}"
        for rf in jc.REF_FIELDS:
            val = r.values.get(rf)
            if not isinstance(val, str):
                errors.append(f"{rel} [{obj_lbl}] 字段「{rf}」引用值必须为字符串（收到 {val!r}）")
            else:
                _check_ref(obj_lbl, vr, rf, val, "兵种 JID", valid_jids, van_jids, mgs._JOB_SENTINELS)
        _check_ref(
            obj_lbl, vr, "乗り物", str(r.values.get("乗り物", "") or ""),
            "坐骑 RID", valid_rids, van_rids, mgs._RIDE_SENTINELS,
        )
        _check_ref(
            obj_lbl, vr, "支援効果", str(r.values.get("支援効果", "") or ""),
            "支援效果分组", valid_supports, van_supports,
        )
        for iid_f in ("CC必要アイテム", "CC表示武器"):
            _check_ref(
                obj_lbl, vr, iid_f, str(r.values.get(iid_f, "") or ""),
                "道具 IID", final_iids, van_iids, mgs._ITEM_SENTINELS,
            )
        for iid in (r.values.get("専用装備", []) or []):
            _check_ref(
                obj_lbl, vr, "専用装備", str(iid or ""),
                "专用装备 IID", final_iids, van_iids, mgs._ITEM_SENTINELS,
            )
        for sf, _slbl in jc.SKILL_ARRAY_FIELDS:
            for sid in (r.values.get(sf, []) or []):
                _check_ref(
                    obj_lbl, vr, sf, str(sid or ""),
                    "特技 SID", final_sids, van_sids, mgs._SKILL_SENTINELS,
                )
        for pid in (r.values.get("CC禁止キャラ", []) or []):
            _check_ref(
                obj_lbl, vr, "CC禁止キャラ", str(pid or ""),
                "角色 PID", final_pids, van_pids,
            )

    if rt is not None:
        van_rmap = {r.key: r for r in van_rt.rows if r.key} if van_rt is not None else {}
        for rr in rt.rows:
            if not rr.key:
                continue
            vrr = van_rmap.get(rr.key)
            obj_lbl = f"乗り物/{rr.key}"
            _check_ref(
                obj_lbl, vrr, "重複変換", str(rr.values.get("重複変換", "") or ""),
                "坐骑 RID", valid_rids, van_rids, mgs._RIDE_SENTINELS,
            )
            for rsf, _rslbl in jc.RIDE_SKILL_ARRAY_FIELDS:
                for sid in (rr.values.get(rsf, []) or []):
                    _check_ref(
                        obj_lbl, vrr, rsf, str(sid or ""),
                        "特技 SID", final_sids, van_sids, mgs._SKILL_SENTINELS,
                    )

    return errors, warnings


def validate_merged_outputs_standalone(
    plan: MergePlan,
    final_bins: dict[str, tuple[bytes, gb.BinFile]],
    *,
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]] | None = None,
    warning_details_out: list[str] | None = None,
    vanilla_bins: dict[str, gb.BinFile] | None = None,
) -> list[str]:
    """Validate final merged `.bin` files and cross-file references with zero open editor sessions."""
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Binary container & scalar range verification
    parsed_map: dict[str, gb.BinFile] = {}
    for rel_path, (blob, bf) in sorted(final_bins.items()):
        try:
            mt.verify_raw_bin_bytes(blob)
            reparsed = gb.read_bin(blob)
        except Exception as exc:
            errors.append(f"{rel_path} 二进制格式校验失败：{exc}")
            continue
        parsed_map[rel_path] = reparsed
        r_viol = mgs._describe_bin_range_violation(reparsed, rel_path)
        if r_viol:
            errors.append(r_viol)

    # 2. Growth.bin duplicate category check
    growth_bf = parsed_map.get("GameData/Growth.bin")
    if growth_bf is not None:
        g_dups = ma.validate_growth_list_categories(growth_bf)
        for d in g_dups:
            errors.append(
                f"GameData/Growth.bin [成長リスト/{d['group']}] 字段「カテゴリ」存在重复类别：{d['row']} (x{d['count']})"
            )

    # 3. Person.bin + Reliance.bin coordinated post-merge integrity (with all conflicts resolved)
    view = _MergedLayeredView(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        parsed_map,
        preloaded_vanilla_bins=vanilla_bins,
    )
    if "GameData/Person.bin" in parsed_map or "GameData/Reliance.bin" in parsed_map:
        van_p_bf = view.resolve_vanilla_bin("Person.bin")
        van_r_bf = view.resolve_vanilla_bin("Reliance.bin")
        if van_p_bf is not None:
            p_blob = (
                final_bins["GameData/Person.bin"][0]
                if "GameData/Person.bin" in final_bins
                else (plan.vanilla_gamedata / "Person.bin").read_bytes()
            )
            r_blob = (
                final_bins["GameData/Reliance.bin"][0]
                if "GameData/Reliance.bin" in final_bins
                else None
            )
            pb_list, rb_list = _check_person_reliance_post_integrity(
                van_p_bf,
                p_blob,
                van_r_bf,
                r_blob,
                person_conflict_fields=set(),
            )
            for rkey, reason in pb_list:
                errors.append(f"GameData/Person.bin [{rkey}] {reason}")
            for rkey, reason in rb_list:
                errors.append(f"GameData/Reliance.bin [{rkey}] {reason}")

    # 4. Layered final vs vanilla ID catalogs
    final_sids = view.resolve_table_ids(("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル")
    van_sids = view.resolve_table_ids(("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル", vanilla_only=True)
    final_iids = view.resolve_table_ids(("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム")
    van_iids = view.resolve_table_ids(("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム", vanilla_only=True)
    final_pids = view.resolve_table_ids(("Person.bin",), "個人")
    van_pids = view.resolve_table_ids(("Person.bin",), "個人", vanilla_only=True)
    final_jids = view.resolve_table_ids(("Job.bin",), "兵種")
    van_jids = view.resolve_table_ids(("Job.bin",), "兵種", vanilla_only=True)
    final_rids = view.resolve_table_ids(("Job.bin",), "乗り物")
    van_rids = view.resolve_table_ids(("Job.bin",), "乗り物", vanilla_only=True)
    final_legion_ids = view.resolve_table_ids(("Legion.bin",), "軍団兵")
    van_legion_ids = view.resolve_table_ids(("Legion.bin",), "軍団兵", vanilla_only=True)
    final_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧")
    van_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧", vanilla_only=True)

    # 5. Standalone Job.bin validation (triggers when Job.bin or any referenced ID table changed)
    job_related_changed = any(
        k in parsed_map
        for k in ("GameData/Job.bin", "GameData/Skill.bin", "GameData/Item.bin", "GameData/Person.bin")
    )
    if job_related_changed:
        final_job_bf = view.resolve_final_bin("Job.bin")
        van_job_bf = view.resolve_vanilla_bin("Job.bin")
        if final_job_bf is not None:
            j_errs, j_warns = _validate_job_bin_standalone(
                final_job_bf,
                van_job_bf,
                final_sids=final_sids,
                van_sids=van_sids,
                final_iids=final_iids,
                van_iids=van_iids,
                final_pids=final_pids,
                van_pids=van_pids,
            )
            errors.extend(j_errs)
            warnings.extend(j_warns)

    # 6. Deleted-skill references across ALL layered final bins
    if final_sids is not None and van_sids is not None:
        deleted_sids = van_sids - final_sids
        if deleted_sids:
            scan_bins: dict[str, gb.BinFile] = {}
            for fn in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
                bf = view.resolve_final_bin(fn)
                if bf is not None:
                    scan_bins[fn] = bf
            for rel_path, bf in parsed_map.items():
                if rel_path.startswith("GameData/Dispos/"):
                    scan_bins[rel_path[len("GameData/"):]] = bf
            for sid in sorted(deleted_sids):
                refs = mgs._find_deleted_skill_refs_in_final_bins(sid, scan_bins)
                for ref in refs[:8]:
                    errors.append(f"删除的特技仍被引用：{ref} -> {sid}")

    # 7. Per-file newly-introduced missing skill references (with file, object, field, ID)
    if final_sids is not None:
        for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Costume.bin"):
            rel_path = f"GameData/{fname}"
            bf = parsed_map.get(rel_path)
            if bf is None:
                continue
            van_bf = view.resolve_vanilla_bin(fname)
            van_ref_set = set(_iter_skill_ref_tuples(van_bf, fname)) if van_bf is not None else set()
            seen_err: set[tuple[str, str, str]] = set()
            for obj, fld, sid in _iter_skill_ref_tuples(bf, fname):
                if sid in final_sids:
                    continue
                was_preexisting_invalid = (obj, fld, sid) in van_ref_set and (
                    van_sids is None or sid not in van_sids
                )
                if was_preexisting_invalid:
                    continue
                key = (obj, fld, sid)
                if key not in seen_err:
                    seen_err.add(key)
                    errors.append(f"{rel_path} [{obj}] 字段「{fld}」引用了不存在的特技 SID：{sid}")

    # 8. Person.bin newly-introduced missing Job / Item / Ride / Reliance references
    person_bf = parsed_map.get("GameData/Person.bin")
    if person_bf is not None or (
        (van_jids is not None and final_jids is not None and (van_jids - final_jids))
        or (van_iids is not None and final_iids is not None and (van_iids - final_iids))
        or (van_rids is not None and final_rids is not None and (van_rids - final_rids))
    ):
        eff_person_bf = view.resolve_final_bin("Person.bin")
        van_person_bf = view.resolve_vanilla_bin("Person.bin")
        if eff_person_bf is not None:
            pt = eff_person_bf.table("個人")
            vpt = van_person_bf.table("個人") if van_person_bf is not None else None
            van_pmap = {r.key: r for r in vpt.rows if r.key} if vpt is not None else {}
            if pt is not None:
                for r in pt.rows:
                    if not r.key:
                        continue
                    vr = van_pmap.get(r.key)
                    obj = f"個人/{r.key}"
                    # Job refs
                    if final_jids is not None:
                        for jf in ("兵種", "前期デフォルト兵種", "後期デフォルト兵種"):
                            cur_v = r.values.get(jf)
                            van_v = vr.values.get(jf) if vr is not None else None
                            tokens = cur_v if isinstance(cur_v, list) else ([cur_v] if cur_v else [])
                            van_tokens = set(van_v) if isinstance(van_v, list) else ({van_v} if van_v else set())
                            for jid in tokens:
                                jid_s = str(jid or "")
                                if not jid_s or jid_s in mgs._JOB_SENTINELS or jid_s in final_jids:
                                    continue
                                if jid_s in van_tokens and (van_jids is None or jid_s not in van_jids):
                                    continue
                                errors.append(f"GameData/Person.bin [{obj}] 字段「{jf}」引用了不存在的兵种 JID：{jid_s}")
                    # Item refs
                    if final_iids is not None:
                        for itf in ("初期アイテム", "落下アイテム", "落下アイテム3部", "固有アイテム"):
                            cur_items = [str(x) for x in (r.values.get(itf, []) or []) if x]
                            van_items = {str(x) for x in (vr.values.get(itf, []) or []) if x} if vr is not None else set()
                            for iid in cur_items:
                                if iid in mgs._ITEM_SENTINELS or iid in final_iids:
                                    continue
                                if iid in van_items and (van_iids is None or iid not in van_iids):
                                    continue
                                errors.append(f"GameData/Person.bin [{obj}] 字段「{itf}」引用了不存在的道具 IID：{iid}")
                    # Ride ref
                    if final_rids is not None:
                        cur_rid = str(r.values.get("自動騎乗", "") or "")
                        van_rid = str(vr.values.get("自動騎乗", "") or "") if vr is not None else ""
                        if cur_rid and cur_rid not in mgs._RIDE_SENTINELS and cur_rid not in final_rids:
                            if not (cur_rid == van_rid and (van_rids is None or cur_rid not in van_rids)):
                                errors.append(f"GameData/Person.bin [{obj}] 字段「自動騎乗」引用了不存在的坐骑 RID：{cur_rid}")
                    # Reliance ref
                    if final_rel_rids is not None:
                        cur_rel = str(r.values.get("支援関係", "") or "")
                        van_rel = str(vr.values.get("支援関係", "") or "") if vr is not None else ""
                        if cur_rel and cur_rel not in mgs._RIDE_SENTINELS and cur_rel not in final_rel_rids:
                            if not (cur_rel == van_rel and (van_rel_rids is None or cur_rel not in van_rel_rids)):
                                errors.append(f"GameData/Person.bin [{obj}] 字段「支援関係」引用了不存在的支援矩阵 RID：{cur_rel}")

    # 9. Dispos/*.bin newly-introduced missing Person / Item / Ride / Legion references
    if (
        final_pids is not None
        or final_iids is not None
        or final_rids is not None
        or final_legion_ids is not None
    ):
        for rel_path, bf in sorted(parsed_map.items()):
            if not rel_path.lower().startswith("gamedata/dispos/"):
                continue
            dt = bf.table("配置")
            if dt is None:
                continue
            van_bf = view.resolve_vanilla_bin(rel_path[len("GameData/"):])
            vdt = van_bf.table("配置") if van_bf is not None else None
            van_gmap = {g.name: g for g in vdt.groups} if vdt is not None else {}
            for grp in dt.groups:
                vgrp = van_gmap.get(grp.name)
                for idx, row in enumerate(grp.rows):
                    vrow = vgrp.rows[idx] if (vgrp is not None and idx < len(vgrp.rows)) else None
                    obj = f"配置/{grp.name}[#{idx}]"
                    if final_pids is not None:
                        cur_pid = str(row.values.get("個人", "") or "")
                        van_pid = str(vrow.values.get("個人", "") or "") if vrow is not None else ""
                        if cur_pid and cur_pid not in _PERSON_SENTINELS and cur_pid not in final_pids:
                            if not (cur_pid == van_pid and (van_pids is None or cur_pid not in van_pids)):
                                errors.append(f"{rel_path} [{obj}] 字段「個人」引用了不存在的角色 PID：{cur_pid}")
                    if final_iids is not None:
                        for ik, _dk in mc.ITEM_SLOTS:
                            cur_it = str(row.values.get(ik, "") or "")
                            van_it = str(vrow.values.get(ik, "") or "") if vrow is not None else ""
                            if cur_it and cur_it not in mgs._ITEM_SENTINELS and cur_it not in final_iids:
                                if not (cur_it == van_it and (van_iids is None or cur_it not in van_iids)):
                                    errors.append(f"{rel_path} [{obj}] 字段「{ik}」引用了不存在的道具 IID：{cur_it}")
                    if final_rids is not None:
                        cur_rid = str(row.values.get("乗り物", "") or "")
                        van_rid = str(vrow.values.get("乗り物", "") or "") if vrow is not None else ""
                        if cur_rid and cur_rid not in mgs._RIDE_SENTINELS and cur_rid not in final_rids:
                            if not (cur_rid == van_rid and (van_rids is None or cur_rid not in van_rids)):
                                errors.append(f"{rel_path} [{obj}] 字段「乗り物」引用了不存在的坐骑 RID：{cur_rid}")
                    if final_legion_ids is not None:
                        cur_lid = str(row.values.get("軍団兵", "") or "")
                        van_lid = str(vrow.values.get("軍団兵", "") or "") if vrow is not None else ""
                        if cur_lid and cur_lid not in mgs._LEGION_SENTINELS and cur_lid not in final_legion_ids:
                            if not (cur_lid == van_lid and (van_legion_ids is None or cur_lid not in van_legion_ids)):
                                errors.append(f"{rel_path} [{obj}] 字段「軍団兵」引用了不存在的军团兵 LID：{cur_lid}")

        # 9b. When vanilla PIDs / IIDs / RIDs / LIDs were deleted, also check unmodified vanilla Dispos/*.bin
        deleted_pids = (van_pids - final_pids) if (van_pids is not None and final_pids is not None) else set()
        deleted_iids = (van_iids - final_iids) if (van_iids is not None and final_iids is not None) else set()
        deleted_rids = (van_rids - final_rids) if (van_rids is not None and final_rids is not None) else set()
        deleted_lids = (van_legion_ids - final_legion_ids) if (van_legion_ids is not None and final_legion_ids is not None) else set()
        if deleted_pids or deleted_iids or deleted_rids or deleted_lids:
            dispos_dir = plan.vanilla_gamedata / "Dispos"
            parsed_lower = {k.lower() for k in parsed_map}
            if dispos_dir.is_dir():
                for dp in sorted(dispos_dir.rglob("*.bin")):
                    rel_path = f"GameData/Dispos/{dp.relative_to(dispos_dir).as_posix()}"
                    if rel_path.lower() in parsed_lower:
                        continue
                    try:
                        vbf = gb.read_bin(dp)
                    except Exception:
                        continue
                    vdt = vbf.table("配置")
                    if vdt is None:
                        continue
                    for grp in vdt.groups:
                        for idx, row in enumerate(grp.rows):
                            obj = f"配置/{grp.name}[#{idx}]"
                            if deleted_pids:
                                pid = str(row.values.get("個人", "") or "")
                                if pid in deleted_pids:
                                    errors.append(f"{rel_path} [{obj}] 字段「個人」引用了已删除的角色 PID：{pid}")
                            if deleted_iids:
                                for ik, _dk in mc.ITEM_SLOTS:
                                    it = str(row.values.get(ik, "") or "")
                                    if it in deleted_iids:
                                        errors.append(f"{rel_path} [{obj}] 字段「{ik}」引用了已删除的道具 IID：{it}")
                            if deleted_rids:
                                rid = str(row.values.get("乗り物", "") or "")
                                if rid in deleted_rids:
                                    errors.append(f"{rel_path} [{obj}] 字段「乗り物」引用了已删除的坐骑 RID：{rid}")
                            if deleted_lids:
                                lid = str(row.values.get("軍団兵", "") or "")
                                if lid in deleted_lids:
                                    errors.append(f"{rel_path} [{obj}] 字段「軍団兵」引用了已删除的军团兵 LID：{lid}")

    # 10. Terrain TID reference validation against final effective Terrain.bin
    parsed_lower_all = {k.lower() for k in parsed_map}
    tbin_modified = "gamedata/terrain.bin" in parsed_lower_all
    if staged_terrains or tbin_modified:
        final_tids = view.resolve_table_ids(("Terrain.bin",), "地形属性")
        van_tids: set[str] | None = None
        if tbin_modified:
            tbin_plan = next((fp for k, fp in plan.files.items() if k.lower() == "gamedata/terrain.bin"), None)
            try:
                van_tbin_bf = view.resolve_vanilla_bin_strict("Terrain.bin")
            except MergeValidationError as exc:
                errors.append(str(exc))
                van_tbin_bf = None
            else:
                if van_tbin_bf is not None:
                    vtbl = van_tbin_bf.table("地形属性")
                    van_tids = {r.key for r in vtbl.rows if r.key} if vtbl is not None else None
                    if vtbl is None:
                        errors.append("原版 Terrain.bin 缺少「地形属性」定义表，无法确认地形定义是否被删除")
                elif tbin_plan is not None and tbin_plan.in_vanilla:
                    errors.append("原版 Terrain.bin 已缺失或无法访问，无法确认地形定义是否被删除")
            if final_tids is None and (tbin_plan is not None and tbin_plan.in_vanilla):
                errors.append("合并后的 Terrain.bin 缺少「地形属性」定义表，无法完成地形引用完整性校验")
        else:
            van_tids = view.resolve_table_ids(("Terrain.bin",), "地形属性", vanilla_only=True)
        deleted_tids = (van_tids - final_tids) if (van_tids is not None and final_tids is not None) else set()

        def _record_deleted_tid_refs(rel_path: str, refs: list[tuple[str, str]]) -> None:
            per_tid_first: dict[str, str] = {}
            per_tid_cnt: dict[str, int] = {}
            for loc_str, tid in refs:
                if tid in deleted_tids:
                    per_tid_first.setdefault(tid, loc_str)
                    per_tid_cnt[tid] = per_tid_cnt.get(tid, 0) + 1
            for tid in sorted(per_tid_first):
                cnt = per_tid_cnt[tid]
                first_loc = per_tid_first[tid]
                if cnt == 1:
                    errors.append(
                        f"{rel_path} [{first_loc}] 引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )
                else:
                    errors.append(
                        f"{rel_path} [{first_loc}] 等共 {cnt} 处引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )

        unk_export_entries: list[tuple[str, str, str]] = []
        staged_terr_map = staged_terrains or {}
        for rel_path, (build_res, _vp) in sorted(staged_terr_map.items()):
            if deleted_tids:
                refs = mmt.collect_terrain_tid_references(
                    build_res.expected_doc,
                    modified_out_of_view_slots=build_res.modified_out_of_view_slots,
                    include_all_out_of_view=build_res.is_new_file,
                )
                _record_deleted_tid_refs(rel_path, refs)
            if final_tids is not None:
                for loc_str, tid in build_res.introduced_tids:
                    if not tid or tid in final_tids or tid in deleted_tids:
                        continue
                    unk_export_entries.append((rel_path, loc_str, tid))

        if unk_export_entries:
            agg_w, det_w, _by_f = _aggregate_unknown_tid_warnings(unk_export_entries, verb="使用了")
            warnings.extend(agg_w)
            if warning_details_out is not None:
                warning_details_out.extend(det_w)

        # 10b. When vanilla TIDs were deleted from Terrain.bin, strictly verify all unchanged & inherited vanilla terrains
        if deleted_tids:
            staged_lower = {k.lower() for k in staged_terr_map}
            del_preview = ", ".join(sorted(deleted_tids)[:3])

            # Fail closed on any vanilla Terrains/ directory scan or symlink issue (analysis or export stage)
            seen_scan_err: set[str] = set()
            for scan_err in list(plan.vanilla_terrain_scan_errors) + view._van_index.terrain_scan_issues():
                if scan_err not in seen_scan_err:
                    seen_scan_err.add(scan_err)
                    errors.append(
                        f"核验已删除地形定义（{del_preview}）的反向引用失败：{scan_err}"
                    )

            live_vanilla_terrains = dict(view._van_index.iter_matching(mmt.is_terrain_rel_path))
            all_check_rels = sorted(set(live_vanilla_terrains) | set(plan.vanilla_terrain_rels))
            for rel_path in all_check_rels:
                if rel_path.lower() in staged_lower:
                    continue
                tp = live_vanilla_terrains.get(rel_path)
                if tp is None:
                    tp = find_vanilla_file(
                        plan.vanilla_root, plan.vanilla_gamedata, rel_path, van_index=view._van_index
                    )
                if tp is None or not tp.is_file():
                    errors.append(
                        f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时缺失或无法访问"
                    )
                    continue
                try:
                    raw_bytes = tp.read_bytes()
                except OSError as exc:
                    errors.append(
                        f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时读取失败：{exc}"
                    )
                    continue
                try:
                    vdoc = mmt.parse_terrain_strict(raw_bytes, rel_path=rel_path, side_label="原版地形")
                except mmt.TerrainBlockError as exc:
                    errors.append(
                        f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时解析失败：{exc.reason}"
                    )
                    continue
                except Exception as exc:
                    errors.append(
                        f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时校验失败：{exc}"
                    )
                    continue
                vrefs = mmt.collect_terrain_tid_references(mmt._parsed_to_expected(vdoc))
                _record_deleted_tid_refs(rel_path, vrefs)

    if errors:
        preview = "\n".join(f"• {e}" for e in errors[:12])
        tail = f"\n…等共 {len(errors)} 处校验错误" if len(errors) > 12 else ""
        raise MergeValidationError(f"合并结果校验失败，已中止导出：\n{preview}{tail}")

    return warnings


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

    # 1. Blocker & choice completeness checks
    if plan.blocker_count > 0:
        preview = "\n".join(f"• [{b.rel_path}] {b.reason}" for b in plan.blockers[:8])
        raise MergeBlockedError(
            f"当前存在 {plan.blocker_count} 个阻断项，无法导出：\n{preview}"
        )

    unresolved: list[str] = []
    invalid_choices: list[str] = []
    for cid, citem in plan.conflicts.items():
        ch = choices.get(cid)
        if ch is None:
            unresolved.append(f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]")
        elif ch not in VALID_CHOICES:
            invalid_choices.append(f"{citem.rel_path} [{citem.row_display}.{citem.field_display}]={ch!r}")
    if invalid_choices:
        raise MergeConflictUnresolvedError(
            "存在非法的冲突选择值（仅允许 A / B / BASE）：" + "；".join(invalid_choices[:5])
        )
    if unresolved:
        raise MergeConflictUnresolvedError(
            f"尚有 {len(unresolved)} 项冲突未解决，无法导出：" + "；".join(unresolved[:5])
        )

    # 2. Guard against silent baseline RomFS swap & verify inputs on disk have not changed since analysis
    if romfs_root is not None and not _same_optional_root(Path(romfs_root), plan.romfs_root):
        raise MergeStaleInputError(
            "导出参数指定的只读 RomFS 目录与分析阶段不一致，禁止静默切换来源，请重新点击「分析」后再导出。"
        )
    drifts = verify_inputs_unchanged(plan)
    if drifts:
        preview = "\n".join(f"• {d}" for d in drifts[:8])
        raise MergeStaleInputError(
            f"检测到输入文件自分析后已发生变化，请重新点击「分析」后再导出：\n{preview}"
        )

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
    )
    van_index = _VanillaPathIndex(plan.vanilla_root, plan.vanilla_gamedata)

    def _make_resolver(rel_path: str) -> Callable[[dict[str, Any]], str | None]:
        def _resolve(cdict: dict[str, Any]) -> str | None:
            cid = make_conflict_id(
                rel_path,
                str(cdict.get("table", "")),
                str(cdict.get("group", "")),
                str(cdict.get("row_id", "")),
                str(cdict.get("field", "")),
            )
            ch = choices.get(cid)
            return ch if ch in VALID_CHOICES else None
        return _resolve

    # 4. Recompute every output file cleanly from original disk inputs using typed values
    staged_bytes: dict[str, bytes] = {}
    staged_bins: dict[str, tuple[bytes, gb.BinFile]] = {}
    staged_vanilla_bins: dict[str, gb.BinFile] = {}
    staged_msbt: dict[str, tuple[mmm.MsbtBuildResult, Path | None]] = {}
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]] = {}
    staged_faces: dict[str, tuple[mmf.FaceBuildResult, Path | None]] = {}
    reverted_paths: list[str] = []

    p_rel = "GameData/Person.bin"
    r_rel = "GameData/Reliance.bin"
    handled: set[str] = set()

    if p_rel in plan.files or r_rel in plan.files:
        _check_cancelled()
        vp_path = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, p_rel, van_index=van_index)
        vr_path = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, r_rel, van_index=van_index)
        if vp_path is None:
            raise MergeValidationError("原版基线缺少 GameData/Person.bin，无法导出角色合并结果")
        van_p_bytes = vp_path.read_bytes()
        van_p_bf = gb.read_bin(van_p_bytes)
        a_p_bytes = (
            _mod_disk_path(plan.mod_a_root, plan.mod_a_files, p_rel).read_bytes()
            if p_rel in plan.mod_a_files
            else van_p_bytes
        )
        b_p_bytes = (
            _mod_disk_path(plan.mod_b_root, plan.mod_b_files, p_rel).read_bytes()
            if p_rel in plan.mod_b_files
            else van_p_bytes
        )

        involve_r = r_rel in plan.files
        van_r_bytes = vr_path.read_bytes() if (involve_r and vr_path is not None) else None
        van_r_bf = gb.read_bin(van_r_bytes) if van_r_bytes is not None else None
        a_r_bytes = (
            _mod_disk_path(plan.mod_a_root, plan.mod_a_files, r_rel).read_bytes()
            if (involve_r and r_rel in plan.mod_a_files)
            else van_r_bytes
        )
        b_r_bytes = (
            _mod_disk_path(plan.mod_b_root, plan.mod_b_files, r_rel).read_bytes()
            if (involve_r and r_rel in plan.mod_b_files)
            else van_r_bytes
        )

        merged_p_bytes, merged_r_bytes, pr_info = ma.merge_person_and_reliance(
            van_p_bytes,
            a_p_bytes,
            b_p_bytes,
            van_r_bytes,
            a_r_bytes,
            b_r_bytes,
            person_conflict_resolver=_make_resolver(p_rel),
            reliance_conflict_resolver=_make_resolver(r_rel),
            strict_identity=True,
        )
        if pr_info.get("person", {}).get("conflicts"):
            raise MergeConflictUnresolvedError(
                f"GameData/Person.bin 仍存在未解决冲突：{pr_info['person']['conflicts'][:3]}"
            )
        if pr_info.get("reliance", {}).get("conflicts"):
            raise MergeConflictUnresolvedError(
                f"GameData/Reliance.bin 仍存在未解决冲突：{pr_info['reliance']['conflicts'][:3]}"
            )

        if p_rel in plan.files:
            mt.verify_raw_bin_bytes(merged_p_bytes)
            mp_bf = gb.read_bin(merged_p_bytes)
            if _bins_structurally_equal(van_p_bf, mp_bf):
                reverted_paths.append(p_rel)
            else:
                staged_bytes[p_rel] = merged_p_bytes
                staged_bins[p_rel] = (merged_p_bytes, mp_bf)
            handled.add(p_rel)

        if involve_r and merged_r_bytes is not None and van_r_bf is not None:
            mt.verify_raw_bin_bytes(merged_r_bytes)
            mr_bf = gb.read_bin(merged_r_bytes)
            if _bins_structurally_equal(van_r_bf, mr_bf):
                reverted_paths.append(r_rel)
            else:
                staged_bytes[r_rel] = merged_r_bytes
                staged_bins[r_rel] = (merged_r_bytes, mr_bf)
            handled.add(r_rel)

    for rel_posix, fp in sorted(plan.files.items()):
        if rel_posix in handled:
            continue
        _check_cancelled()
        a_disk_p = _mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel_posix)
        b_disk_p = _mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel_posix)
        if fp.category == "msbt":
            vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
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
            staged_msbt[rel_posix] = (build_res, vp)
            if build_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert build_res.zst_bytes is not None
                staged_bytes[rel_posix] = build_res.zst_bytes
            continue

        if fp.category == "terrain":
            vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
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
            staged_faces[rel_posix] = (f_res, vp)
            if f_res.omitted:
                reverted_paths.append(rel_posix)
            else:
                assert f_res.zst_bytes is not None
                staged_bytes[rel_posix] = f_res.zst_bytes
            continue

        if fp.category == "resource":
            if fp.strategy in ("copy_a", "copy_same"):
                blob = a_disk_p.read_bytes()
            elif fp.strategy == "copy_b":
                blob = b_disk_p.read_bytes()
            else:
                raise MergeBlockedError(f"资源文件 {rel_posix} 无法导出（策略：{fp.strategy}）")
            vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
            if vp is not None and vp.read_bytes() == blob:
                reverted_paths.append(rel_posix)
            else:
                staged_bytes[rel_posix] = blob
            continue

        # Regular GameData/**/*.bin
        if not fp.in_vanilla:
            if fp.strategy in ("copy_a", "copy_same"):
                blob = a_disk_p.read_bytes()
            elif fp.strategy == "copy_b":
                blob = b_disk_p.read_bytes()
            else:
                raise MergeBlockedError(f"无原版数据表 {rel_posix} 无法导出（策略：{fp.strategy}）")
            mt.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)
            staged_bytes[rel_posix] = blob
            staged_bins[rel_posix] = (blob, bf)
            continue

        vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
        if vp is None:
            raise MergeStaleInputError(f"原版基线文件已缺失：{rel_posix}")
        van_bytes = vp.read_bytes()
        van_bf = gb.read_bin(van_bytes)
        staged_vanilla_bins[rel_posix] = van_bf

        if fp.strategy == "copy_a" and fp.conflict_count == 0:
            blob = a_disk_p.read_bytes()
            mt.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)
        elif fp.strategy == "copy_b" and fp.conflict_count == 0:
            blob = b_disk_p.read_bytes()
            mt.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)
        elif fp.strategy == "copy_same" and fp.conflict_count == 0:
            blob = a_disk_p.read_bytes()
            mt.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)
        else:
            a_bf = gb.read_bin(a_disk_p) if rel_posix in plan.mod_a_files else van_bf
            b_bf = gb.read_bin(b_disk_p) if rel_posix in plan.mod_b_files else van_bf
            blob, m_info = ma.merge_bin_three_way(
                van_bf,
                a_bf,
                b_bf,
                conflict_resolver=_make_resolver(rel_posix),
                strict_identity=True,
            )
            if m_info.get("conflicts"):
                raise MergeConflictUnresolvedError(
                    f"{rel_posix} 仍存在未解决冲突：{m_info['conflicts'][:3]}"
                )
            mt.verify_raw_bin_bytes(blob)
            bf = gb.read_bin(blob)

        if _bins_structurally_equal(van_bf, bf):
            reverted_paths.append(rel_posix)
        else:
            staged_bytes[rel_posix] = blob
            staged_bins[rel_posix] = (blob, bf)

    # Check case-insensitive path collisions across staged outputs
    seen_out_lower: dict[str, str] = {}
    for rel_posix in sorted(staged_bytes):
        lk = rel_posix.lower()
        if lk in seen_out_lower and seen_out_lower[lk] != rel_posix:
            raise MergePathError(
                f"输出路径存在大小写冲突：{seen_out_lower[lk]!r} 与 {rel_posix!r}"
            )
        seen_out_lower[lk] = rel_posix

    # 5. Standalone post-merge validation (works with zero editor sessions open)
    _check_cancelled()
    val_warning_details: list[str] = []
    val_warnings = validate_merged_outputs_standalone(
        plan,
        staged_bins,
        staged_terrains=staged_terrains,
        warning_details_out=val_warning_details,
        vanilla_bins=staged_vanilla_bins,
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
        if any(p.name.lower() == "romfs" for p in stage_romfs.iterdir()):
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
                mt.verify_raw_bin_bytes(disk_bytes)
                readback_bins[rel_posix] = gb.read_bin(disk_bytes)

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

        for cid, citem in plan.conflicts.items():
            if citem.table in ("MSBT", "地形", "头像"):
                continue
            ch = choices[cid]
            expected_val = (
                citem.a_val if ch == CHOICE_A else (citem.b_val if ch == CHOICE_B else citem.base_val)
            )
            if citem.rel_path in readback_bins:
                rb_bf = readback_bins[citem.rel_path]
            else:
                vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, citem.rel_path, van_index=van_index)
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
            if not found or ma._norm_json(actual_val) != ma._norm_json(expected_val):
                raise MergeValidationError(
                    f"回读核对失败：{citem.rel_path} [{citem.row_display}.{citem.field_display}] "
                    f"预期={expected_val!r}，实际={actual_val!r}"
                )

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
        fmt_label = "/".join(fmt_parts) + "格式"

        return {
            "target": out_romfs,
            "files": [str(out_romfs / rel) for rel in written_rels],
            "rel_paths": written_rels,
            "written_count": len(written_rels),
            "reverted_paths": sorted(reverted_paths),
            "resolved_conflicts": len(plan.conflicts),
            "auto_merged": plan.auto_count,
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
