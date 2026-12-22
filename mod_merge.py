"""mod_merge.py - Headless (no-Tk) two-Mod three-way merge analysis and export engine.

Phase 1: Read-only analysis (`analyze_merge`) producing a deterministic `MergePlan`
with input manifests/digests, Chinese-preferred display labels (keeping raw IDs),
auto-merged items, uniquely-identified resolvable field conflicts, and blockers.
"""
from __future__ import annotations

import collections
import copy
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any, Callable
import unicodedata

import gamedata_bin as gb
import job_config as jc
import map_config as mc
import merge_adapters as ma
import mod_global_save as mgs
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_preflight as mmpf
from mod_merge_preflight import PreflightIssue, PreflightReport, preflight_merge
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


def _is_valid_choice(val: Any) -> bool:
    """Safely check whether `val` is a valid choice string without raising TypeError on unhashable types."""
    return isinstance(val, str) and val in VALID_CHOICES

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
    "header_extra": "文件头附加字段",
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
    "icon_add_a": "新增图标(A)",
    "icon_add_b": "新增图标(B)",
    "icon_add_same": "两侧同新增图标",
    "icon_del_a": "删除图标(A)",
    "icon_del_b": "删除图标(B)",
    "icon_del_same": "两侧同删除图标",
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

RESOURCE_TABLE_NAME = "普通资源"
RESOURCE_FIELD_NAME = "file"
RESOURCE_FIELD_DISPLAY = "整个文件"
RESOURCE_DROP_ADDED_DISPLAY = "不保留新增（省略输出）"
RESOURCE_REVERT_BASE_DISPLAY = "恢复原版（省略输出）"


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


def make_resource_conflict_id(rel_posix: str) -> str:
    """Build a canonical conflict identifier for a whole-file plain RomFS resource conflict."""
    return json.dumps(
        ["resource", rel_posix],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def parse_resource_conflict_id(cid: str) -> str | None:
    """Strictly parse a plain resource conflict identifier, returning canonical `rel_posix` or None."""
    if not isinstance(cid, str) or not cid:
        return None
    try:
        parsed = json.loads(cid)
    except Exception:
        return None
    if not isinstance(parsed, list) or len(parsed) != 2:
        return None
    if parsed[0] != "resource" or not isinstance(parsed[1], str) or not parsed[1]:
        return None
    rel_posix = parsed[1]
    if cid != make_resource_conflict_id(rel_posix):
        return None
    return rel_posix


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
    icon_meta: dict[str, Any] | None = None
    struct_meta: dict[str, Any] | None = None
    dispos_meta: dict[str, Any] | None = None
    resource_meta: dict[str, Any] | None = None
    semantic_fp: dict[str, Any] | None = None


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
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "choose_resource" | "merge_bin" | "merge_person_reliance" | "blocked"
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
    person_serial_context: dict[str, Any] | None = None
    track_vanilla_terrains: bool = False
    vanilla_terrain_rels: tuple[str, ...] = ()
    vanilla_terrain_scan_errors: tuple[str, ...] = ()
    track_vanilla_dispos: bool = False
    vanilla_dispos_rels: tuple[str, ...] = ()
    vanilla_dispos_scan_errors: tuple[str, ...] = ()
    tracked_absent_companions: tuple[str, ...] = ()
    tracked_absent_resources: tuple[str, ...] = ()
    face_baseline_records: dict[str, FaceBaselineRecord] = field(default_factory=dict)
    icon_baseline_records: dict[str, FaceBaselineRecord] = field(default_factory=dict)
    icon_job_pairs: dict[str, Any] = field(default_factory=dict)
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
            if not _is_valid_choice(choices.get(cid))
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


# ---------------------------------------------------------------------------
# Phase 1: Read-Only Analysis Engine
# ---------------------------------------------------------------------------

def _is_gamedata_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and rel_posix.lower().endswith(".bin")


def _is_dispos_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return (
        len(parts) >= 3
        and parts[0].lower() == "gamedata"
        and parts[1].lower() == "dispos"
        and rel_posix.lower().endswith(".bin")
    )


def _is_special_data_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and parts[-1].lower() == "data.bin"


def _bins_structurally_equal(van_bf: gb.BinFile, mod_bf: gb.BinFile) -> bool:
    """Return True iff header, table schemas, row/group order, effective metadata, and typed values match."""
    return mmbs.bins_structurally_equal_exact(van_bf, mod_bf)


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
        field_display=str(ev.get("field_display") or (resolver.format_field(fname) if fname else "")),
        base_val=ev.get("base"),
        a_val=ev.get("incoming"),
        b_val=ev.get("ours"),
        auto_result=ev.get("result"),
        status=status,
        status_label=_STATUS_LABELS.get(status, status),
        reason=str(ev.get("reason", "")),
        conflict_id=None,
        base_absent=bool(ev.get("base_absent", False)),
    )


_PLAN_FP_MOD: Any = None


def _get_plan_fp_mod() -> Any:
    global _PLAN_FP_MOD
    if _PLAN_FP_MOD is None:
        import mod_merge_plan as mmp_mod
        _PLAN_FP_MOD = mmp_mod
    return _PLAN_FP_MOD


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

    # Explicit Phase 3D structural conflict branch (typed, never matched by reason string or fake field)
    if c.get("conflict_kind") == "bin_struct":
        obj_kind = str(c.get("object_kind") or "row")
        raw_key = row_key or group
        cid = str(c.get("conflict_id") or mmbs.make_struct_conflict_id(rel_path, table, group, obj_kind, raw_key))
        row_disp = resolver.format_object(raw_key) if obj_kind == "row" else (group or raw_key)
        field_disp = str(
            c.get("field_display")
            or (mmbs.BIN_FIELD_GROUP_DISPLAY if obj_kind == "group" else mmbs.BIN_FIELD_ROW_DISPLAY)
        )
        smeta = c.get("struct_meta")
        if not bool(c.get("resolvable")) or not raw_key or not isinstance(smeta, dict):
            return _make_blocker_item(
                rel_path,
                reason,
                table=table,
                group=group,
                row_key=raw_key,
                row_display=row_disp,
                field_name="",
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        if cid in seen_cids:
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复结构冲突标识：{table}/{group or raw_key}",
                table=table,
                group=group,
                row_key=raw_key,
                row_display=row_disp,
                field_name="",
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        type_lbl = str(smeta.get("conflict_type_label") or "结构冲突")
        sfp = _get_plan_fp_mod().compute_bin_struct_semantic_fp(
            rel_path, table, group, raw_key, smeta
        )
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id or (f"struct_group:{raw_key}" if obj_kind == "group" else f"struct_row:{raw_key}"),
            row_key=raw_key,
            row_display=row_disp,
            field="",
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=f"待解决：{type_lbl}",
            reason=reason,
            conflict_id=cid,
            base_absent=bool(c.get("base_absent", False)),
            struct_meta=smeta,
            semantic_fp=sfp,
        )

    # Explicit Phase 3G Dispos unit / composite / whole-row conflict branch
    if c.get("conflict_kind") == "dispos":
        dmeta = c.get("dispos_meta")
        cid = str(c.get("conflict_id") or "")
        if not bool(c.get("resolvable")) or not cid or not isinstance(dmeta, dict):
            return _make_blocker_item(
                rel_path,
                reason,
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_key or group,
                field_name=fname,
                field_display=str(c.get("field_display") or fname),
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        if cid in seen_cids:
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复 Dispos 冲突标识：{group}/行{dmeta.get('excel_row')}",
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_key or group,
                field_name=fname,
                field_display=str(c.get("field_display") or fname),
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        row_disp = mmd.format_dispos_row_display_from_meta(
            dmeta, person_name_fn=resolver.resolve_id_zh
        )
        field_disp = str(c.get("field_display") or dmeta.get("unit_label") or fname)
        type_lbl = str(dmeta.get("conflict_type_label") or "配置冲突")
        sfp = _get_plan_fp_mod().compute_dispos_semantic_fp(rel_path, group, dmeta)
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id or f"er:{int(dmeta.get('excel_row') or 0)}",
            row_key=row_key or row_disp,
            row_display=row_disp,
            field=fname,
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=f"待解决：{type_lbl}",
            reason=reason,
            conflict_id=cid,
            base_absent=bool(c.get("base_absent", False)),
            dispos_meta=dmeta,
            semantic_fp=sfp,
        )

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
        sfp = _get_plan_fp_mod().compute_bin_field_semantic_fp(
            rel_path,
            table,
            group,
            row_id,
            fname,
            field_type=str(c.get("field_type") or ""),
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            identity_anchor=c.get("identity_anchor"),
            row_key=row_key,
        )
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
            semantic_fp=sfp,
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


def _find_rel_by_lower(container: Any, target_lower: str) -> str | None:
    """Return the canonical relative path in `container` matching `target_lower` case-insensitively."""
    for k in container:
        if str(k).lower() == target_lower:
            return str(k)
    return None


def compute_effective_person_slot_remaps(
    plan: MergePlan,
    choices: dict[str, str],
) -> dict[str, dict[str, int]]:
    """Predict deterministic `Person.通し番号` remaps under the user's current conflict `choices`."""
    ctx = plan.person_serial_context
    if not isinstance(ctx, dict):
        return dict(plan.person_slot_remaps)

    vanilla_used: set[int] = {int(s) for s in (ctx.get("base_fixed_serials") or ()) if int(s) > 0}
    for ex in ctx.get("existing_conflict_rows") or ():
        scid = ex.get("struct_cid")
        fcid = ex.get("field_cid")
        ser: int | None = ex.get("base_serial")
        if scid:
            ch = choices.get(scid)
            if ch == CHOICE_A:
                ser = ex.get("a_serial")
            elif ch == CHOICE_B:
                ser = ex.get("b_serial")
            else:
                ser = ex.get("base_serial")
        elif fcid:
            ch = choices.get(fcid)
            if ch == CHOICE_A:
                ser = ex.get("a_serial")
            elif ch == CHOICE_B:
                ser = ex.get("b_serial")
            else:
                ser = ex.get("base_serial")
        if ser is not None and int(ser) > 0:
            vanilla_used.add(int(ser))

    new_entries: list[tuple[str, int, str, bool]] = []
    for ne in ctx.get("new_entries") or ():
        pid = str(ne.get("pid", ""))
        cid = ne.get("cid")
        if cid is None:
            new_entries.append((pid, int(ne.get("serial", 0) or 0), str(ne.get("origin", "BOTH")), False))
        else:
            ch = choices.get(cid)
            if ch == CHOICE_A:
                new_entries.append((pid, int(ne.get("a_serial", 0) or 0), "A", True))
            elif ch == CHOICE_B:
                new_entries.append((pid, int(ne.get("b_serial", 0) or 0), "B", True))

    try:
        return mmbs.allocate_person_serial_slots(new_entries, vanilla_used, ma.PREFERRED_SERIAL_SLOTS)
    except ValueError:
        return {}


def _make_person_remap_item(
    p_rel: str,
    pid: str,
    remap: dict[str, int],
    *,
    row_display: str,
    field_display: str,
) -> MergeItem:
    """Create a deterministic `auto_remap` MergeItem from a computed `Person.通し番号` remap."""
    return MergeItem(
        item_id=json.dumps(["remap", p_rel, pid], ensure_ascii=False, separators=(",", ":")),
        kind="auto",
        rel_path=p_rel,
        table="個人",
        group="",
        row_id=f"key:{pid}",
        row_key=pid,
        row_display=row_display,
        field="通し番号",
        field_display=field_display,
        base_val="（新增）",
        a_val=f"槽位 {remap['from']} 存在冲突",
        b_val=remap["from"],
        auto_result=remap["to"],
        status="auto_remap",
        status_label=_STATUS_LABELS["auto_remap"],
        reason=f"新增角色 {pid} 的通行编号 ({remap['from']}) 存在槽位冲突，自动重排为 {remap['to']}",
    )


def build_effective_items_for_choices(
    plan: MergePlan,
    choices: dict[str, str],
) -> tuple[list[MergeItem], dict[str, list[MergeItem]], dict[str, dict[str, int]]]:
    """Return `(effective_all_items, effective_file_items, effective_person_remaps)` for current `choices`.

    Keeps the main table, detail view, auto-merge count, file tree, notice bar, and export result
    100% consistent whenever structural/field choices change `Person.通し番号` remaps.
    """
    eff_remaps = compute_effective_person_slot_remaps(plan, choices)
    ctx = plan.person_serial_context
    if not isinstance(ctx, dict):
        return list(plan.items), {rel: list(fp.items) for rel, fp in plan.files.items()}, eff_remaps

    p_rel = str(ctx.get("p_rel") or "GameData/Person.bin")
    pid_displays = ctx.get("pid_displays") or {}
    fld_disp = str(ctx.get("field_display") or "通行编号 (通し番号)")

    eff_file_items: dict[str, list[MergeItem]] = {}
    eff_all_items: list[MergeItem] = []
    for rel, fp in plan.files.items():
        if rel == p_rel:
            base_items = [it for it in fp.items if it.status != "auto_remap"]
            live_remap_items = [
                _make_person_remap_item(
                    p_rel,
                    pid,
                    rm,
                    row_display=str(pid_displays.get(pid) or pid),
                    field_display=fld_disp,
                )
                for pid, rm in sorted(eff_remaps.items())
            ]
            combined = live_remap_items + base_items
            eff_file_items[rel] = combined
            eff_all_items.extend(combined)
        else:
            copied = list(fp.items)
            eff_file_items[rel] = copied
            eff_all_items.extend(copied)
    return eff_all_items, eff_file_items, eff_remaps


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
    *,
    p_rel: str = "GameData/Person.bin",
    r_rel: str = "GameData/Reliance.bin",
    van_index: _VanillaPathIndex | None = None,
) -> tuple[dict[str, FilePlan], list[str], dict[str, dict[str, int]], dict[str, Any] | None]:
    """Analyze coordinated `GameData/Person.bin` + `GameData/Reliance.bin` merge."""
    in_a_p = p_rel in a_files
    in_b_p = p_rel in b_files
    in_a_r = r_rel in a_files
    in_b_r = r_rel in b_files

    vp_path = find_vanilla_file(van_base, van_gd, p_rel, van_index=van_index)
    vr_path = find_vanilla_file(van_base, van_gd, r_rel, van_index=van_index)
    if vp_path is not None:
        vanilla_files.setdefault(p_rel, _digest_file(vp_path, p_rel))
    if vr_path is not None:
        vanilla_files.setdefault(r_rel, _digest_file(vr_path, r_rel))

    file_plans: dict[str, FilePlan] = {}
    unchanged: list[str] = []
    slot_remaps: dict[str, dict[str, int]] = {}
    person_serial_ctx: dict[str, Any] | None = None

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    # Missing vanilla Person.bin or Reliance.bin when needed
    if (in_a_p or in_b_p or in_a_r or in_b_r) and vp_path is None:
        if in_a_p or in_b_p:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=False,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, "原版基线缺少 GameData/Person.bin，无法执行角色合并", seq=_next_seq())],
            )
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
        return file_plans, unchanged, slot_remaps, person_serial_ctx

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
        return file_plans, unchanged, slot_remaps, person_serial_ctx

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
        return file_plans, unchanged, slot_remaps, person_serial_ctx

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
        return file_plans, unchanged, slot_remaps, person_serial_ctx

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
            enable_structural_conflicts=True,
            format_field_fn=resolver.format_field,
            a_person_present=in_a_p,
            b_person_present=in_b_p,
            person_rel_path=p_rel,
            reliance_rel_path=r_rel,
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
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    slot_remaps = dict(info.get("slot_remaps") or {})
    p_items: list[MergeItem] = []
    r_items: list[MergeItem] = []

    for pid, remap in sorted(slot_remaps.items()):
        p_items.append(
            _make_person_remap_item(
                p_rel,
                pid,
                remap,
                row_display=resolver.format_object(pid),
                field_display=resolver.format_field("通し番号"),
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

    if not has_struct_blocker and merged_p_bytes and p_rel in file_plans and file_plans[p_rel].blocker_count == 0:
        van_pt = van_p_bf.table("個人")
        a_pt = a_p_bf.table("個人")
        b_pt = b_p_bf.table("個人")
        mp_bf = gb.read_bin(merged_p_bytes)
        mp_tbl = mp_bf.table("個人")
        if van_pt is not None and a_pt is not None and b_pt is not None and mp_tbl is not None:
            base_pmap = {r.key: r for r in van_pt.rows if r.key}
            a_pmap = {r.key: r for r in a_pt.rows if r.key}
            b_pmap = {r.key: r for r in b_pt.rows if r.key}
            mp_map = {r.key: r for r in mp_tbl.rows if r.key}
            struct_cids = {
                it.row_key: it.conflict_id
                for it in p_items
                if it.kind == "conflict" and it.table == "個人" and it.struct_meta is not None and it.conflict_id
            }
            serial_fcids = {
                it.row_key: it.conflict_id
                for it in p_items
                if it.kind == "conflict" and it.table == "個人" and it.struct_meta is None and it.field == "通し番号" and it.conflict_id
            }
            base_fixed_serials: set[int] = set()
            existing_conflict_rows: list[dict[str, Any]] = []
            for pid, br in base_pmap.items():
                scid = struct_cids.get(pid)
                fcid = serial_fcids.get(pid)
                if scid or fcid:
                    existing_conflict_rows.append({
                        "pid": pid,
                        "struct_cid": scid,
                        "field_cid": fcid,
                        "base_serial": int(br.values.get("通し番号", 0) or 0),
                        "a_serial": int(a_pmap[pid].values.get("通し番号", 0) or 0) if pid in a_pmap else None,
                        "b_serial": int(b_pmap[pid].values.get("通し番号", 0) or 0) if pid in b_pmap else None,
                    })
                elif pid in mp_map:
                    ser = int(mp_map[pid].values.get("通し番号", 0) or 0)
                    if ser > 0:
                        base_fixed_serials.add(ser)
            new_entries_ctx: list[dict[str, Any]] = []
            for pid in sorted((set(a_pmap) | set(b_pmap)) - set(base_pmap)):
                scid = struct_cids.get(pid)
                if scid:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": scid,
                        "a_serial": int(a_pmap[pid].values.get("通し番号", 0) or 0) if pid in a_pmap else 0,
                        "b_serial": int(b_pmap[pid].values.get("通し番号", 0) or 0) if pid in b_pmap else 0,
                    })
                elif pid in a_pmap and pid in b_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(a_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "BOTH",
                    })
                elif pid in a_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(a_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "A",
                    })
                elif pid in b_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(b_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "B",
                    })
            person_serial_ctx = {
                "p_rel": p_rel,
                "base_fixed_serials": sorted(base_fixed_serials),
                "existing_conflict_rows": existing_conflict_rows,
                "new_entries": new_entries_ctx,
                "pid_displays": {
                    pid: resolver.format_object(pid)
                    for pid in (set(a_pmap) | set(b_pmap)) - set(base_pmap)
                },
                "field_display": resolver.format_field("通し番号"),
            }

    return file_plans, unchanged, slot_remaps, person_serial_ctx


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
            new_bf = gb.read_bin(chosen_bytes)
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
        if mmd.is_dispos_rel_path(rel_posix):
            disp_tbl, disp_blks = mmd.validate_dispos_bin_structure(new_bf, "新增文件", rel_posix)
            blk_items: list[MergeItem] = []
            for db in disp_blks:
                blk_items.append(_make_blocker_item(
                    rel_posix,
                    str(db.get("reason") or "新增 Dispos 文件结构无效"),
                    table=mmd.DISPOS_TABLE_NAME,
                    group=str(db.get("group") or ""),
                    row_key=str(db.get("row") or ""),
                    seq=_next_seq(),
                ))
            if disp_tbl is not None and not disp_blks and not mmd.dispos_indices_valid(new_bf):
                blk_items.append(_make_blocker_item(
                    rel_posix,
                    f"新增 Dispos 文件 {rel_posix} 存在非法或重复的分组/行容器索引 idx，已阻断",
                    table=mmd.DISPOS_TABLE_NAME,
                    seq=_next_seq(),
                ))
            if blk_items:
                return (
                    FilePlan(
                        rel_path=rel_posix,
                        category="special",
                        in_vanilla=False,
                        in_a=in_a,
                        in_b=in_b,
                        strategy="blocked",
                        blocker_count=len(blk_items),
                        items=blk_items,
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
        if mmd.is_dispos_rel_path(rel_posix):
            merged_bytes, info = mmd.merge_dispos_three_way(
                van_bf,
                a_bf if a_bf is not None else van_bf,
                b_bf if b_bf is not None else van_bf,
                rel_path=rel_posix,
                a_file_present=in_a,
                b_file_present=in_b,
                events=events,
                person_name_fn=resolver.resolve_id_zh,
            )
        else:
            merged_bytes, info = ma.merge_bin_three_way(
                van_bf,
                a_bf if a_bf is not None else van_bf,
                b_bf if b_bf is not None else van_bf,
                events=events,
                strict_identity=True,
                enable_structural_conflicts=True,
                rel_path=rel_posix,
                format_field_fn=resolver.format_field,
                a_file_present=in_a,
                b_file_present=in_b,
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
    if not any(it.kind == "blocker" for it in items) and merged_bytes and not info.get("preview_write_skipped"):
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
) -> tuple[FilePlan | None, bool, list[str]]:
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
        return None, True, []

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
            sfp = _get_plan_fp_mod().compute_msbt_semantic_fp(
                rel_posix,
                ana.lang,
                row_key,
                encoding=ana.encoding,
                base_blob=rec.base_blob,
                a_blob=rec.a_blob,
                b_blob=rec.b_blob,
                base_aux=rec.base_aux,
                a_aux=rec.a_aux,
                b_aux=rec.b_aux,
            )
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
                    semantic_fp=sfp,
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
        list(ana.warnings),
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
            sfp = (
                _get_plan_fp_mod().compute_terrain_semantic_fp(rel_posix, rec.semantic_raw)
                if isinstance(rec.semantic_raw, dict)
                else None
            )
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
                    semantic_fp=sfp,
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
            sfp = _get_plan_fp_mod().compute_face_semantic_fp(
                rel_posix,
                rec.sarc_entry,
                rec.texture_name,
                base_summary=rec.base_summary,
                a_summary=rec.a_summary,
                b_summary=rec.b_summary,
            )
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
                    semantic_fp=sfp,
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


def _load_icon_companion_bins_for_analysis(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    van_index: _VanillaPathIndex,
    mod_a_root: Path,
    a_files: dict[str, FileDigest],
    mod_b_root: Path,
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    absent_companions_out: set[str],
) -> tuple[list[tuple[str, str, str, bool, gb.BinFile]], list[str], list[tuple[str, str]]]:
    """Load available companion BINs for icon reference association, drift digests & anomaly blockers."""
    side_bin_sources: list[tuple[str, str, str, bool, gb.BinFile]] = []
    notes: list[str] = []
    dep_blockers: list[tuple[str, str]] = []
    pack_kind = mmi.icon_pack_kind(rel_posix)
    a_by_low = {k.lower(): k for k in a_files}
    b_by_low = {k.lower(): k for k in b_files}
    for comp_rel, table_name, is_dlc in mmi.icon_companion_bins_for_rel(rel_posix):
        van_bf: gb.BinFile | None = None
        vp, dep_err = _resolve_icon_companion_vanilla_strict(van_base, van_gd, comp_rel)
        if dep_err is not None:
            dep_blockers.append((comp_rel, dep_err))
            notes.append(dep_err)
            vanilla_files[comp_rel] = FileDigest(
                rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
            )
        elif vp is not None and vp.is_file():
            if comp_rel not in vanilla_files:
                try:
                    vanilla_files[comp_rel] = _digest_file(vp, comp_rel)
                except OSError as exc:
                    vanilla_files[comp_rel] = FileDigest(
                        rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                    )
                    dep_blockers.append((comp_rel, f"无法读取原版依赖文件 {comp_rel}：{exc}"))
            try:
                van_bf = gb.read_bin(vp)
                vtbl_c = van_bf.table(table_name)
                if vtbl_c is None:
                    notes.append(f"依赖表 {comp_rel} 缺少目标表「{table_name}」（导出校验将拦截）")
                else:
                    s_errs = mmi.validate_icon_table_schema(
                        pack_kind, vtbl_c, comp_rel, is_dlc=is_dlc, stage_label="原版"
                    )
                    if s_errs:
                        notes.append(f"{s_errs[0]}（导出校验将拦截）")
                    else:
                        side_bin_sources.append(("原版", comp_rel, table_name, is_dlc, van_bf))
            except Exception as exc:
                notes.append(f"依赖表 {comp_rel} 读取失败（导出校验将拦截）：{exc}")
                dep_blockers.append((comp_rel, f"无法解析原版依赖表 {comp_rel}：{exc}"))
        else:
            absent_companions_out.add(comp_rel)
        # Resolve effective BIN for Mod A and Mod B (explicit mod override, or inherit vanilla BIN)
        for side_lbl, mroot, fmap, low_map in (
            ("Mod A", mod_a_root, a_files, a_by_low),
            ("Mod B", mod_b_root, b_files, b_by_low),
        ):
            mkey = low_map.get(comp_rel.lower())
            if mkey is not None:
                mp_p = _mod_disk_path(mroot, fmap, mkey)
                if mp_p.is_file():
                    try:
                        mbf = gb.read_bin(mp_p)
                        mtbl_c = mbf.table(table_name)
                        if mtbl_c is None:
                            notes.append(f"{side_lbl} 的 {comp_rel} 缺少目标表「{table_name}」（导出校验将拦截）")
                        else:
                            ms_errs = mmi.validate_icon_table_schema(
                                pack_kind, mtbl_c, comp_rel, is_dlc=is_dlc, stage_label=side_lbl
                            )
                            if ms_errs:
                                notes.append(f"{ms_errs[0]}（导出校验将拦截）")
                            else:
                                side_bin_sources.append((side_lbl, comp_rel, table_name, is_dlc, mbf))
                    except Exception:
                        pass
            elif van_bf is not None:
                vtbl_c2 = van_bf.table(table_name)
                if vtbl_c2 is not None and not mmi.validate_icon_table_schema(
                    pack_kind, vtbl_c2, comp_rel, is_dlc=is_dlc, stage_label="原版"
                ):
                    side_bin_sources.append((side_lbl, comp_rel, table_name, is_dlc, van_bf))
    return side_bin_sources, notes, dep_blockers


def _analyze_icon_file(
    rel_posix: str,
    base_rec: FaceBaselineRecord,
    a_path: Path | None,
    b_path: Path | None,
    resolver: MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
    *,
    van_base: Path,
    van_gd: Path,
    van_index: _VanillaPathIndex,
    mod_a_root: Path,
    a_files: dict[str, FileDigest],
    mod_b_root: Path,
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    absent_companions_out: set[str],
) -> tuple[FilePlan | None, bool, dict[str, Any], list[str], list[str]]:
    """Analyze a `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst` archive at per-texture granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    pack_stem = mmi.icon_pack_stem(rel_posix)
    pack_kind = mmi.icon_pack_kind(rel_posix)
    pack_lbl = mmi.icon_pack_label(rel_posix)
    if base_rec.tier == "error":
        blk = _make_blocker_item(
            rel_posix,
            base_rec.error or f"解析 {rel_posix} 原版基线来源失败",
            table="图标",
            group=pack_stem,
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field_name="texture",
            field_display=f"{pack_lbl}基线",
            base_val=base_rec.source_label,
            a_val=f"Mod A {pack_lbl}包" if a_path is not None else mmi.ICON_ABSENT_SIDE_DISPLAY,
            b_val=f"Mod B {pack_lbl}包" if b_path is not None else mmi.ICON_ABSENT_SIDE_DISPLAY,
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="icon",
                in_vanilla=base_rec.exists,
                in_a=a_path is not None,
                in_b=b_path is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
                notes=[f"基线来源：{base_rec.source_label}"],
            ),
            False,
            {},
            [],
            [],
        )

    van_bytes = base_rec.resolved_path.read_bytes() if (base_rec.exists and base_rec.resolved_path is not None) else None
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmi.analyze_icon_merge(rel_posix, van_bytes, a_bytes, b_bytes)
    if ana.unchanged:
        return None, True, {}, [], []

    bin_sources, dep_notes, dep_blockers = _load_icon_companion_bins_for_analysis(
        rel_posix,
        van_base,
        van_gd,
        van_index,
        mod_a_root,
        a_files,
        mod_b_root,
        b_files,
        vanilla_files,
        absent_companions_out,
    )
    # Build deduplicated 3-way association map: each side resolves against its OWN effective texture set
    all_lookup_names = ana.vanilla_tex_names | ana.a_tex_names | ana.b_tex_names
    eff_a_names = ana.a_tex_names if ana.in_a else ana.vanilla_tex_names
    eff_b_names = ana.b_tex_names if ana.in_b else ana.vanilla_tex_names
    refs_by_tex: dict[str, list[mmi.IconRefTarget]] = {}
    if bin_sources and all_lookup_names:
        refs_by_tex = mmi.merge_icon_refs_three_way(
            pack_kind,
            ana.vanilla_tex_names,
            eff_a_names,
            eff_b_names,
            bin_sources,
            zh_lookup=resolver.resolve_id_zh,
        )

    items: list[MergeItem] = []
    warn_msgs: list[str] = []
    warn_dets: list[str] = []

    for rec in ana.records:
        tname = rec.texture_name
        t_refs = refs_by_tex.get(tname)
        # For job _Clr layer, also show parent base sprite's associated jobs
        if not t_refs and pack_kind == "job" and mmi.is_job_clr_texture_name(tname):
            t_refs = refs_by_tex.get(mmi.job_pair_base_name(tname))
        # Deduplicate refs by (base source bin without side tag? No, keep per-source distinct!)
        ref_tuple = tuple(t_refs) if t_refs else ()
        role = ""
        partner_name = ""
        if pack_kind == "job" and rec.field == "texture" and tname:
            partner_name = mmi.job_pair_partner_name(tname)
            p_exists = partner_name in all_lookup_names
            role = mmi.job_layer_role(tname, partner_exists=p_exists)
        row_disp = (
            mmi.format_icon_row_display(tname, pack_kind, list(ref_tuple))
            if (rec.field == "texture" and tname)
            else (rec.row_display or Path(rel_posix).name)
        )
        field_disp = rec.field_display
        if pack_kind == "job" and rec.field == "texture" and role:
            field_disp = f"贴图 · {mmi.job_layer_role_label(role)}"
        elif rec.field == "texture":
            field_disp = f"{pack_lbl}贴图"

        imeta: dict[str, Any] = {
            "sarc_entry": rec.sarc_entry,
            "texture_name": tname,
            "pack_stem": pack_stem,
            "pack_kind": pack_kind,
            "pack_label": pack_lbl,
            "base_summary": rec.base_summary,
            "a_summary": rec.a_summary,
            "b_summary": rec.b_summary,
            "diff_attrs": rec.diff_attrs,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
            "refs": ref_tuple,
            "refs_summary": mmi.format_icon_refs_summary(list(ref_tuple)) if rec.field == "texture" else "",
            "layer_role": role,
            "partner_name": partner_name,
        }
        if rec.kind == "blocker":
            blk = _make_blocker_item(
                rel_posix,
                rec.reason,
                table="图标",
                group=pack_stem,
                row_key=rec.row_key,
                row_display=row_disp,
                field_name=rec.field,
                field_display=field_disp,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                seq=_next_seq(),
            )
            blk.icon_meta = imeta
            items.append(blk)
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Icon",
                rec.sarc_entry,
                tname,
                "texture",
            )
            if cid in seen_cids:
                blk = _make_blocker_item(
                    rel_posix,
                    f"检测到无法唯一定位的重复图标冲突标识：{rel_posix}::{rec.sarc_entry}::{tname}",
                    table="图标",
                    group=pack_stem,
                    row_key=rec.row_key,
                    row_display=row_disp,
                    field_name=rec.field,
                    field_display=field_disp,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
                blk.icon_meta = imeta
                items.append(blk)
                continue
            seen_cids.add(cid)
            sfp = _get_plan_fp_mod().compute_icon_semantic_fp(
                rel_posix,
                rec.sarc_entry,
                tname,
                base_summary=rec.base_summary,
                a_summary=rec.a_summary,
                b_summary=rec.b_summary,
            )
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="图标",
                    group=pack_stem,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=row_disp,
                    field=rec.field,
                    field_display=field_disp,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                    icon_meta=imeta,
                    semantic_fp=sfp,
                )
            )
            continue

        iid = json.dumps(
            ["icon_auto", rel_posix, rec.sarc_entry, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="图标",
                group=pack_stem,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=row_disp,
                field=rec.field,
                field_display=field_disp,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
                icon_meta=imeta,
            )
        )

    # Surface Job layer issues (non-resolvable blockers block at analysis; warnings & resolvable issues notify)
    for jissue in ana.job_issues:
        if jissue.severity == "blocker" and not jissue.resolvable_by_choice:
            blk = _make_blocker_item(
                rel_posix,
                jissue.message,
                table="图标",
                group=pack_stem,
                row_key=jissue.base_name,
                row_display=f"{jissue.base_name} / {jissue.clr_name}",
                field_name="job_layer",
                field_display="兵种分层校验",
                base_val="原版分层",
                a_val="见子项",
                b_val="见子项",
                seq=_next_seq(),
            )
            blk.icon_meta = {
                "sarc_entry": mmi.TARGET_BNTX_ENTRY,
                "texture_name": jissue.base_name,
                "pack_stem": pack_stem,
                "pack_kind": pack_kind,
                "pack_label": pack_lbl,
                "layer_role": "pair_issue",
                "partner_name": jissue.clr_name,
                "baseline_tier": base_rec.tier,
                "baseline_source_label": base_rec.source_label,
                "baseline_path": base_rec.resolved_path,
                "baseline_sha256": base_rec.sha256,
            }
            items.append(blk)
        else:
            warn_msgs.append(jissue.message)
            warn_dets.append(jissue.message)

    # Surface companion BIN path/read anomalies as explicit blockers
    for dep_rel, dep_msg in dep_blockers:
        blk = _make_blocker_item(
            rel_posix,
            dep_msg,
            table="图标",
            group=pack_stem,
            row_key=Path(dep_rel).name,
            row_display=dep_rel,
            field_name="companion_bin",
            field_display="依赖表校验",
            base_val="异常/不可读",
            a_val="—",
            b_val="—",
            seq=_next_seq(),
        )
        blk.icon_meta = {
            "sarc_entry": mmi.TARGET_BNTX_ENTRY,
            "texture_name": "",
            "pack_stem": pack_stem,
            "pack_kind": pack_kind,
            "pack_label": pack_lbl,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
        }
        items.append(blk)

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    notes = [f"基线来源：{base_rec.source_label}", *dep_notes, *ana.notes]
    if pack_kind == "job" and ana.in_vanilla:
        notes.append(f"原版兵种分层：{ana.job_pair_count_vanilla} 组配对 + {ana.job_standalone_count_vanilla} 张独立图")
    return (
        FilePlan(
            rel_path=rel_posix,
            category="icon",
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
        ana.job_pairs,
        warn_msgs,
        warn_dets,
    )


def _analyze_resource_file(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    seq_box: list[int],
    *,
    van_index: _VanillaPathIndex | None = None,
    a_dig: FileDigest | None = None,
    b_dig: FileDigest | None = None,
    seen_cids: set[str] | None = None,
    absent_resources_out: set[str] | None = None,
) -> tuple[FilePlan | None, bool]:
    """Analyze a plain RomFS resource file with strict baseline checks and whole-file A/B/BASE conflict resolution."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    def _size_lbl(dig: FileDigest | None, absent_lbl: str) -> str:
        if dig is None:
            return absent_lbl
        return f"{dig.size} B ({dig.sha256[:8]})"

    def _blocked_plan(reason: str, *, in_van: bool, in_a: bool, in_b: bool, van_d: FileDigest | None = None, a_d: FileDigest | None = None, b_d: FileDigest | None = None) -> tuple[FilePlan, bool]:
        absent_m = "沿用原版" if in_van else "（无）"
        blk = _make_blocker_item(
            rel_posix,
            reason,
            row_key=Path(rel_posix).name,
            row_display=rel_posix,
            field_display=RESOURCE_FIELD_DISPLAY,
            base_val=_size_lbl(van_d, "（无原版）"),
            a_val=_size_lbl(a_d, absent_m),
            b_val=_size_lbl(b_d, absent_m),
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="resource",
                in_vanilla=in_van,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    v_state, van_path, v_err = _probe_vanilla_file_strict(
        van_base, van_gd, rel_posix, van_index=van_index
    )
    if v_state == "error":
        vanilla_files[rel_posix] = FileDigest(
            rel_path=rel_posix, size=-1, sha256="__READ_ERROR__", disk_rel=rel_posix
        )
        return _blocked_plan(
            f"原版普通资源 {rel_posix} 路径异常或无法读取：{v_err}",
            in_van=False,
            in_a=(a_path is not None),
            in_b=(b_path is not None),
            a_d=a_dig,
            b_d=b_dig,
        )

    van_bytes: bytes | None = None
    van_dig: FileDigest | None = None
    if v_state == "present" and van_path is not None:
        try:
            van_bytes = van_path.read_bytes()
        except OSError as exc:
            vanilla_files[rel_posix] = FileDigest(
                rel_path=rel_posix, size=-1, sha256="__READ_ERROR__", disk_rel=rel_posix
            )
            return _blocked_plan(
                f"读取原版普通资源 {rel_posix} 失败：{exc}",
                in_van=True,
                in_a=(a_path is not None),
                in_b=(b_path is not None),
                a_d=a_dig,
                b_d=b_dig,
            )
        van_dig = FileDigest(
            rel_path=rel_posix,
            size=len(van_bytes),
            sha256=hashlib.sha256(van_bytes).hexdigest(),
            disk_rel=rel_posix,
        )
        vanilla_files.setdefault(rel_posix, van_dig)
    elif absent_resources_out is not None:
        absent_resources_out.add(rel_posix)

    def _same_digest(d1: FileDigest | None, d2: FileDigest | None) -> bool:
        return d1 is not None and d2 is not None and d1.size == d2.size and d1.sha256 == d2.sha256

    def _is_valid_digest(dig: FileDigest | None) -> bool:
        return (
            isinstance(dig, FileDigest)
            and not isinstance(dig.size, bool)
            and isinstance(dig.size, int)
            and dig.size >= 0
            and isinstance(dig.sha256, str)
            and len(dig.sha256) == 64
            and dig.sha256 != "__READ_ERROR__"
        )

    a_dig_eff: FileDigest | None = None
    if a_path is not None:
        if a_dig is not None:
            if not _is_valid_digest(a_dig):
                return _blocked_plan(
                    f"Mod A 普通资源 {rel_posix} 的扫描摘要无效或读取失败",
                    in_van=(van_dig is not None),
                    in_a=True,
                    in_b=(b_path is not None),
                    van_d=van_dig,
                    b_d=b_dig,
                )
            a_dig_eff = a_dig
        else:
            try:
                a_bytes = a_path.read_bytes()
            except OSError as exc:
                return _blocked_plan(
                    f"读取 Mod A 普通资源 {rel_posix} 失败：{exc}",
                    in_van=(van_dig is not None),
                    in_a=True,
                    in_b=(b_path is not None),
                    van_d=van_dig,
                    b_d=b_dig,
                )
            a_dig_eff = FileDigest(
                rel_path=rel_posix,
                size=len(a_bytes),
                sha256=hashlib.sha256(a_bytes).hexdigest(),
                disk_rel=rel_posix,
            )

    b_dig_eff: FileDigest | None = None
    if b_path is not None:
        if b_dig is not None:
            if not _is_valid_digest(b_dig):
                return _blocked_plan(
                    f"Mod B 普通资源 {rel_posix} 的扫描摘要无效或读取失败",
                    in_van=(van_dig is not None),
                    in_a=(a_dig_eff is not None),
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                )
            b_dig_eff = b_dig
        else:
            try:
                b_bytes = b_path.read_bytes()
            except OSError as exc:
                return _blocked_plan(
                    f"读取 Mod B 普通资源 {rel_posix} 失败：{exc}",
                    in_van=(van_dig is not None),
                    in_a=(a_dig_eff is not None),
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                )
            b_dig_eff = FileDigest(
                rel_path=rel_posix,
                size=len(b_bytes),
                sha256=hashlib.sha256(b_bytes).hexdigest(),
                disk_rel=rel_posix,
            )

    in_van = van_dig is not None
    in_a = a_dig_eff is not None
    in_b = b_dig_eff is not None
    absent_mod = "沿用原版" if in_van else "（无）"
    res_meta: dict[str, Any] = {
        "rel_path": rel_posix,
        "base_digest": van_dig,
        "a_digest": a_dig_eff,
        "b_digest": b_dig_eff,
    }

    if in_a and not in_b:
        if in_van and _same_digest(a_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_a", "copy_a", "保留 A 资源"
    elif in_b and not in_a:
        if in_van and _same_digest(b_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_b", "copy_b", "保留 B 资源"
    elif _same_digest(a_dig_eff, b_dig_eff):
        if in_van and _same_digest(a_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_same", "copy_same", "两侧一致，保留一份"
    else:
        # Both A and B present with different digests
        if in_van and _same_digest(a_dig_eff, van_dig):
            status, strat, res_lbl = "auto_b", "copy_b", "A 与原版相同，采用 B"
        elif in_van and _same_digest(b_dig_eff, van_dig):
            status, strat, res_lbl = "auto_a", "copy_a", "B 与原版相同，采用 A"
        else:
            cid = make_resource_conflict_id(rel_posix)
            plan_mod = _get_plan_fp_mod()
            if len(cid) > plan_mod.MAX_CONFLICT_ID_LEN:
                return _blocked_plan(
                    f"普通资源冲突路径过长（冲突标识超过上限 {plan_mod.MAX_CONFLICT_ID_LEN}），无法进入人工选边：{rel_posix[:96]}…",
                    in_van=in_van,
                    in_a=True,
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                    b_d=b_dig_eff,
                )
            try:
                sfp = plan_mod.compute_resource_semantic_fp(
                    rel_posix,
                    base_digest=van_dig,
                    a_digest=a_dig_eff,
                    b_digest=b_dig_eff,
                )
            except plan_mod.MergePlanError as exc:
                return _blocked_plan(
                    f"普通资源路径不符合方案安全规范，已作为文件级阻断处理：{exc}",
                    in_van=in_van,
                    in_a=True,
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                    b_d=b_dig_eff,
                )
            if seen_cids is not None:
                if cid in seen_cids:
                    return _blocked_plan(
                        f"普通资源冲突 ID 重复：{cid}",
                        in_van=in_van,
                        in_a=True,
                        in_b=True,
                        van_d=van_dig,
                        a_d=a_dig_eff,
                        b_d=b_dig_eff,
                    )
                seen_cids.add(cid)
            reason = (
                f"普通资源 {rel_posix} 在 A 与 B 中内容不同"
                + ("（且均不同于原版）" if in_van else "（且无原版可比）")
                + "；请按整个文件选择 采用 A、采用 B 或 "
                + ("恢复原版" if in_van else "不保留新增")
                + "。导出将原样保留所选来源的全部字节，不检查内部格式与兼容性。"
            )
            citem = MergeItem(
                item_id=cid,
                kind="conflict",
                rel_path=rel_posix,
                table=RESOURCE_TABLE_NAME,
                group="",
                row_id=rel_posix,
                row_key=Path(rel_posix).name,
                row_display=rel_posix,
                field=RESOURCE_FIELD_NAME,
                field_display=RESOURCE_FIELD_DISPLAY,
                base_val=_size_lbl(van_dig, "（无原版）"),
                a_val=_size_lbl(a_dig_eff, absent_mod),
                b_val=_size_lbl(b_dig_eff, absent_mod),
                auto_result=None,
                status="conflict",
                status_label=_STATUS_LABELS["conflict"],
                reason=reason,
                conflict_id=cid,
                base_absent=(not in_van),
                resource_meta=res_meta,
                semantic_fp=sfp,
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="resource",
                    in_vanilla=in_van,
                    in_a=True,
                    in_b=True,
                    strategy="choose_resource",
                    conflict_count=1,
                    items=[citem],
                ),
                False,
            )

    item = MergeItem(
        item_id=json.dumps(["res", rel_posix, _next_seq()], ensure_ascii=False, separators=(",", ":")),
        kind="auto",
        rel_path=rel_posix,
        table=RESOURCE_TABLE_NAME,
        group="",
        row_id=rel_posix,
        row_key=Path(rel_posix).name,
        row_display=rel_posix,
        field=RESOURCE_FIELD_NAME,
        field_display=RESOURCE_FIELD_DISPLAY,
        base_val=_size_lbl(van_dig, "（无原版）"),
        a_val=_size_lbl(a_dig_eff, absent_mod),
        b_val=_size_lbl(b_dig_eff, absent_mod),
        auto_result=res_lbl,
        status=status,
        status_label=_STATUS_LABELS[status],
        base_absent=(not in_van),
        resource_meta=res_meta,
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
    icon_baseline_records: dict[str, FaceBaselineRecord] = {}
    icon_job_pairs: dict[str, Any] = {}
    icon_absent_companions: set[str] = set()
    absent_resources: set[str] = set()
    icon_extra_warnings: list[str] = []
    icon_extra_warning_details: list[str] = []
    msbt_extra_warnings: list[str] = []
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
    _companion_bins = (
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
    )
    absent_companion_candidates: set[str] = set()
    for comp in _companion_bins:
        van_canon, vp_idx, ambig = van_index.resolve(comp)
        vp = vp_idx if (ambig is None and vp_idx is not None and vp_idx.is_file()) else find_vanilla_file(
            van_base, van_gd, comp, van_index=van_index
        )
        if vp is not None:
            canon_key = van_canon or comp
            if canon_key not in vanilla_files:
                try:
                    vanilla_files[canon_key] = _digest_file(vp, canon_key)
                except OSError:
                    vanilla_files[canon_key] = FileDigest(
                        rel_path=canon_key, size=-1, sha256="__READ_ERROR__", disk_rel=canon_key
                    )
        else:
            absent_companion_candidates.add(comp)

    handled: set[str] = set()
    slot_remaps: dict[str, dict[str, int]] = {}
    person_serial_ctx: dict[str, Any] | None = None

    # Coordinated Person.bin + Reliance.bin analysis (case-insensitive logical path match)
    p_rel = _find_rel_by_lower(union_rels, "gamedata/person.bin") or "GameData/Person.bin"
    r_rel = _find_rel_by_lower(union_rels, "gamedata/reliance.bin") or "GameData/Reliance.bin"
    if (p_rel in union_rels or r_rel in union_rels) and (
        "gamedata/person.bin" not in cross_case_blocked and "gamedata/reliance.bin" not in cross_case_blocked
    ):
        pr_plans, pr_unchanged, slot_remaps, person_serial_ctx = _analyze_person_and_reliance(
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
            p_rel=p_rel,
            r_rel=r_rel,
            van_index=van_index,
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
            fp, is_unch, mw_msgs = _analyze_msbt_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                seen_cids,
                seq_box,
            )
            if mw_msgs:
                msbt_extra_warnings.extend(mw_msgs)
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
        elif mmi.is_icon_arc_rel_path(rel_posix):
            base_rec = resolve_icon_baseline_pack(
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
            icon_baseline_records[rel_posix] = base_rec
            fp, is_unch, jp_map, iw_msgs, iw_dets = _analyze_icon_file(
                rel_posix,
                base_rec,
                a_path,
                b_path,
                resolver,
                seen_cids,
                seq_box,
                van_base=van_base,
                van_gd=van_gd,
                van_index=van_index,
                mod_a_root=mod_a_root,
                a_files=a_files,
                mod_b_root=mod_b_root,
                b_files=b_files,
                vanilla_files=vanilla_files,
                absent_companions_out=icon_absent_companions,
            )
            if jp_map:
                icon_job_pairs.update(jp_map)
            icon_extra_warnings.extend(iw_msgs)
            icon_extra_warning_details.extend(iw_dets)
        else:
            fp, is_unch = _analyze_resource_file(
                rel_posix,
                van_base,
                van_gd,
                a_path,
                b_path,
                vanilla_files,
                seq_box,
                van_index=van_index,
                a_dig=a_files.get(rel_posix),
                b_dig=b_files.get(rel_posix),
                seen_cids=seen_cids,
                absent_resources_out=absent_resources,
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
    # If an icon companion BIN changed icon-relevant fields/rows without touching the icon pack itself,
    # track the corresponding baseline icon pack so export validates explicit refs and detects drift.
    _icon_field_names = frozenset({"アイコン名", "表示アイコン", "状態アイコン", "性別"})
    _icon_struct_statuses = frozenset({
        "row_add_a", "row_add_b", "row_add_same",
        "row_del_a", "row_del_b", "row_del_same",
    })
    _bin_to_icon_rel = {
        "gamedata/item.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/item_p0.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/item_p1.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/skill.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/skill_p0.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/skill_p1.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/job.bin": mmi.ICON_JOB_ARC_REL,
    }
    for rel_k, fp_k in sorted_files.items():
        irel = _bin_to_icon_rel.get(rel_k.lower())
        if irel is None or irel in icon_baseline_records:
            continue
        touched_icon_field = (not fp_k.in_vanilla) or any(
            (it.field in _icon_field_names)
            or (it.struct_meta is not None)
            or (it.status in _icon_struct_statuses)
            for it in fp_k.items
        )
        if not touched_icon_field:
            continue
        brec = resolve_icon_baseline_pack(
            irel,
            van_base,
            van_gd,
            romfs_path,
            vanilla_raw=van_raw,
            mod_a_root=mod_a_root,
            mod_b_root=mod_b_root,
        )
        # Always record baseline state including tier="none" so newly appearing packs trigger drift
        icon_baseline_records[irel] = brec
    if icon_baseline_records:
        src_parts = [
            f"{mmi.icon_pack_stem(rel)}={rec.source_label}"
            for rel, rec in sorted(icon_baseline_records.items())
        ]
        baseline_notices.append("图标包原版来源：" + "；".join(src_parts))
    warnings: list[str] = list(icon_extra_warnings)
    warning_details: list[str] = list(icon_extra_warning_details)
    if msbt_extra_warnings:
        preview = "；".join(msbt_extra_warnings[:5])
        suffix = f"…等共 {len(msbt_extra_warnings)} 项" if len(msbt_extra_warnings) > 5 else ""
        warnings.append(
            f"新增 MSBT 辅助区段校验已降级告警并原样透传（{len(msbt_extra_warnings)} 项，不阻断导出）：{preview}{suffix}"
        )
        warning_details.extend(msbt_extra_warnings)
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

    # Track vanilla Dispos/*.bin when a definition file could delete vanilla entries (auto deletion or delete-vs-mod conflict)
    _dispos_def_lows = frozenset({
        "gamedata/item.bin",
        "gamedata/item_p0.bin",
        "gamedata/item_p1.bin",
        "gamedata/job.bin",
        "gamedata/skill.bin",
        "gamedata/skill_p0.bin",
        "gamedata/skill_p1.bin",
        "gamedata/person.bin",
        "gamedata/legion.bin",
    })
    track_vanilla_dispos = False
    for rel_k, fp_k in sorted_files.items():
        if rel_k.lower() not in _dispos_def_lows:
            continue
        for it in fp_k.items:
            if it.status in ("row_del_a", "row_del_b", "row_del_same"):
                track_vanilla_dispos = True
                break
            if isinstance(it.struct_meta, dict) and it.struct_meta.get("conflict_subtype") in ("del_a_mod_b", "mod_a_del_b"):
                track_vanilla_dispos = True
                break
        if track_vanilla_dispos:
            break

    vanilla_dispos_rels: list[str] = []
    vanilla_dispos_scan_errors: list[str] = []
    if track_vanilla_dispos:
        vanilla_dispos_scan_errors = van_index.dispos_scan_issues()
        for d_rel, d_path in van_index.iter_matching(_is_dispos_bin):
            vanilla_dispos_rels.append(d_rel)
            if d_rel not in vanilla_files:
                try:
                    vanilla_files[d_rel] = _digest_file(d_path, d_rel)
                except OSError:
                    vanilla_files[d_rel] = FileDigest(
                        rel_path=d_rel, size=-1, sha256="__READ_ERROR__", disk_rel=d_rel
                    )

    # Track absent companion bins ONLY when directly relevant to files in this batch (derived from unified ref registry)
    _comp_dep_map = _build_companion_dep_map()
    relevant_absent_companions: set[str] = set(icon_absent_companions)
    dispos_plan_rels = [rel_k for rel_k in sorted_files if mmd.is_dispos_rel_path(rel_k)]
    if dispos_plan_rels:
        anchor_disp_fp = sorted_files[dispos_plan_rels[0]]
        for comp_rel, req_tbls in _DISPOS_COMPANION_SPECS:
            vp_c, dep_err = _resolve_companion_vanilla_strict(van_base, van_gd, comp_rel)
            if dep_err is not None:
                vanilla_files[comp_rel] = FileDigest(
                    rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                )
                blk_c = _make_blocker_item(
                    anchor_disp_fp.rel_path,
                    f"核验 Dispos 引用依赖失败：{dep_err}",
                    row_key=Path(comp_rel).name,
                    seq=_next_seq(),
                )
                anchor_disp_fp.items.append(blk_c)
                anchor_disp_fp.blocker_count += 1
                anchor_disp_fp.strategy = "blocked"
                blockers_list.append(blk_c)
                all_items.append(blk_c)
            elif vp_c is not None:
                if comp_rel not in vanilla_files:
                    try:
                        vanilla_files[comp_rel] = _digest_file(vp_c, comp_rel)
                    except OSError as exc:
                        vanilla_files[comp_rel] = FileDigest(
                            rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                        )
                        blk_c = _make_blocker_item(
                            anchor_disp_fp.rel_path,
                            f"无法读取原版 Dispos 引用依赖 {comp_rel}：{exc}",
                            row_key=Path(comp_rel).name,
                            seq=_next_seq(),
                        )
                        anchor_disp_fp.items.append(blk_c)
                        anchor_disp_fp.blocker_count += 1
                        anchor_disp_fp.strategy = "blocked"
                        blockers_list.append(blk_c)
                        all_items.append(blk_c)
                        continue
                try:
                    c_bf = gb.read_bin(vp_c)
                except Exception as exc:
                    blk_c = _make_blocker_item(
                        anchor_disp_fp.rel_path,
                        f"原版 Dispos 引用依赖 {comp_rel} 无法解析：{exc}",
                        row_key=Path(comp_rel).name,
                        seq=_next_seq(),
                    )
                    anchor_disp_fp.items.append(blk_c)
                    anchor_disp_fp.blocker_count += 1
                    anchor_disp_fp.strategy = "blocked"
                    blockers_list.append(blk_c)
                    all_items.append(blk_c)
                else:
                    missing_tbls = [tn for tn in req_tbls if c_bf.table(tn) is None]
                    if missing_tbls:
                        blk_c = _make_blocker_item(
                            anchor_disp_fp.rel_path,
                            f"原版 Dispos 引用依赖 {comp_rel} 缺少必要定义表：{missing_tbls}",
                            row_key=Path(comp_rel).name,
                            seq=_next_seq(),
                        )
                        anchor_disp_fp.items.append(blk_c)
                        anchor_disp_fp.blocker_count += 1
                        anchor_disp_fp.strategy = "blocked"
                        blockers_list.append(blk_c)
                        all_items.append(blk_c)
            else:
                relevant_absent_companions.add(comp_rel)
    for rel_k in sorted_files:
        for dep in _comp_dep_map.get(rel_k.lower(), ()):
            if dep in absent_companion_candidates:
                relevant_absent_companions.add(dep)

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
        person_serial_context=person_serial_ctx,
        track_vanilla_terrains=track_vanilla_terrains,
        vanilla_terrain_rels=tuple(vanilla_terrain_rels),
        vanilla_terrain_scan_errors=tuple(vanilla_terrain_scan_errors),
        track_vanilla_dispos=track_vanilla_dispos,
        vanilla_dispos_rels=tuple(vanilla_dispos_rels),
        vanilla_dispos_scan_errors=tuple(vanilla_dispos_scan_errors),
        tracked_absent_companions=tuple(sorted(relevant_absent_companions)),
        tracked_absent_resources=tuple(sorted(absent_resources)),
        face_baseline_records=face_baseline_records,
        icon_baseline_records=icon_baseline_records,
        icon_job_pairs=icon_job_pairs,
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
    for base_dir in _vanilla_face_candidate_roots(van_base, van_gd, vanilla_raw):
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
        for base_dir in _vanilla_face_candidate_roots(
            plan.vanilla_root, plan.vanilla_gamedata, plan.vanilla_raw
        ):
            for sub in ("CNzh", "JPja", "Msg", "Layout", "UI"):
                bdir = base_dir / sub
                if bdir.is_dir() and _paths_overlap(cand, bdir):
                    raise MergePathError(f"导出目录不能与原版基线子目录重叠：{cand} <-> {bdir}")
        for domain_lbl, rec_map in (
            ("头像", plan.face_baseline_records),
            ("图标", plan.icon_baseline_records),
        ):
            for rec in rec_map.values():
                if rec.exists and rec.resolved_path is not None:
                    res_dir = rec.resolved_path.parent
                    if _paths_overlap(cand, res_dir):
                        raise MergePathError(
                            f"导出目录不能与已解析的原版{domain_lbl}资源目录重叠：{cand} <-> {res_dir}"
                        )
                    if res_dir.name.lower() == "textures" and res_dir.parent.name.lower() == "layout":
                        if _paths_overlap(cand, res_dir.parent):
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

    fname_low = fname.lower()
    if fname_low in ("item.bin", "item_p0.bin", "item_p1.bin"):
        tbl = bf.table("アイテム")
        if tbl is not None:
            for idx, r in enumerate(tbl.rows):
                obj = f"アイテム/{r.key or f'#{idx}'}"
                _add(obj, "使用スキル", r.values.get("使用スキル"))
                for fld in ("装備スキル", "所持スキル", "付与スキル", "解除スキル", "必要スキル", "禁止スキル"):
                    _add(obj, fld, r.values.get(fld))
    elif fname_low == "legion.bin":
        tbl = bf.table("軍団兵")
        if tbl is not None:
            for idx, r in enumerate(tbl.rows):
                obj = f"軍団兵/{r.key or f'#{idx}'}"
                _add(obj, "計略", r.values.get("計略"))
                _add(obj, "追加スキル", r.values.get("追加スキル"))
    elif fname_low == "person.bin":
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
    elif fname_low == "growth.bin":
        ltbl = bf.table("技能習得")
        if ltbl is not None:
            if ltbl.kind == 2:
                for grp in ltbl.groups:
                    for idx, r in enumerate(grp.rows):
                        _add(f"技能習得/{grp.name}[#{idx}]", "スキル", r.values.get("スキル"))
            else:
                for idx, r in enumerate(ltbl.rows):
                    _add(f"技能習得/{r.key or f'#{idx}'}", "スキル", r.values.get("スキル"))
    elif fname_low == "costume.bin":
        ctbl = bf.table("衣装制限")
        if ctbl is not None:
            for idx, r in enumerate(ctbl.rows):
                _add(f"衣装制限/{r.key or f'#{idx}'}", "禁止スキル", r.values.get("禁止スキル"))
    elif fname_low in ("skill.bin", "skill_p0.bin", "skill_p1.bin"):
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
    diag_records_out: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str]]:
    """Standalone session-free Job.bin structural and reference validation."""
    errors: list[str] = []
    warnings: list[str] = []
    rel = "GameData/Job.bin"

    def _emit_job_err(
        msg: str,
        *,
        category: str,
        table: str = "",
        group: str = "",
        row_key: str = "",
        excel_row: int = 0,
        obj_display: str = "",
        field: str = "",
        token: str = "",
        target_kind: str = "",
        row_id: str = "",
    ) -> None:
        errors.append(msg)
        if diag_records_out is not None:
            diag_records_out.append({
                "severity": mmpf.SEV_ERROR,
                "category": category,
                "rel_path": rel,
                "table": table,
                "group": group,
                "row_key": row_key,
                "excel_row": excel_row,
                "obj_display": obj_display or row_key,
                "field": field,
                "token": token,
                "target_kind": target_kind,
                "row_id": row_id,
                "message": msg,
            })

    def _emit_job_warn(
        msg: str,
        *,
        table: str = "",
        group: str = "",
        row_key: str = "",
        excel_row: int = 0,
        obj_display: str = "",
        field: str = "",
        token: str = "",
        target_kind: str = "",
    ) -> None:
        warnings.append(msg)
        if diag_records_out is not None:
            diag_records_out.append({
                "severity": mmpf.SEV_WARNING,
                "category": mmpf.CAT_HISTORICAL_WARNING,
                "rel_path": rel,
                "table": table,
                "group": group,
                "row_key": row_key,
                "excel_row": excel_row,
                "obj_display": obj_display or row_key,
                "field": field,
                "token": token,
                "target_kind": target_kind,
                "message": msg,
            })

    jt = cand_bf.table("兵種")
    if jt is None:
        _emit_job_err(
            f"{rel}: 缺少 '兵種' 表，无法验证结构",
            category=mmpf.CAT_JOB_STRUCTURE,
            table="兵種",
        )
        return errors, warnings
    van_jt = van_bf.table("兵種") if van_bf is not None else None
    van_jmap = {r.key: r for r in van_jt.rows if r.key} if van_jt is not None else {}

    seen_jids: set[str] = set()
    valid_jids: set[str] = set()
    for idx, r in enumerate(jt.rows):
        er = int(getattr(r, "excel_row", 0) or 0)
        if not r.key:
            _emit_job_err(
                f"{rel} [兵種/#{idx}] 缺少兵种 JID",
                category=mmpf.CAT_JOB_STRUCTURE,
                table="兵種",
                row_key="",
                excel_row=er,
                obj_display=f"兵種/#{idx}",
            )
        elif r.key in seen_jids:
            _emit_job_err(
                f"{rel} [兵種/{r.key}] 存在重复兵种 JID: {r.key}",
                category=mmpf.CAT_JOB_STRUCTURE,
                table="兵種",
                row_key=r.key,
                excel_row=er,
                obj_display=f"兵種/{r.key}",
                token=r.key,
                target_kind="JID",
            )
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
                _emit_job_err(
                    f"{rel} [支援効果/#{gi}] 分组名称为空",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    obj_display=f"支援効果/#{gi}",
                )
                continue
            if g.name in valid_supports:
                _emit_job_err(
                    f"{rel} [支援効果/{g.name}] 存在重复分组名称",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    group=g.name,
                    row_key=g.name,
                    obj_display=f"支援効果/{g.name}",
                    token=g.name,
                    target_kind="SUPPORT",
                )
            valid_supports.add(g.name)
            if g.name == jc.SUPPORT_EMPTY_GROUP:
                if len(g.rows) != 0:
                    _emit_job_err(
                        f"{rel} [支援効果/{g.name}] 空占位分组应为 0 行，实际 {len(g.rows)} 行",
                        category=mmpf.CAT_JOB_STRUCTURE,
                        table="支援効果",
                        group=g.name,
                        row_key=g.name,
                        obj_display=f"支援効果/{g.name}",
                        target_kind="SUPPORT",
                    )
            elif len(g.rows) != len(jc.SUPPORT_STAGE_LABELS):
                _emit_job_err(
                    f"{rel} [支援効果/{g.name}] 应固定为 {len(jc.SUPPORT_STAGE_LABELS)} 个阶段行，实际 {len(g.rows)} 行",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    group=g.name,
                    row_key=g.name,
                    obj_display=f"支援効果/{g.name}",
                    target_kind="SUPPORT",
                )
            for ri, sr in enumerate(g.rows):
                for sk, _szh in jc.SUPPORT_STAT_FIELDS:
                    sv = sr.values.get(sk, 0)
                    if isinstance(sv, bool) or not isinstance(sv, int) or sv < lo16 or sv > hi16:
                        _emit_job_err(
                            f"{rel} [支援効果/{g.name}[Lv{ri}]] 字段「{sk}」值 {sv!r} 超出 s16 范围",
                            category=mmpf.CAT_JOB_STRUCTURE,
                            table="支援効果",
                            group=g.name,
                            row_key=g.name,
                            excel_row=int(getattr(sr, "excel_row", 0) or 0),
                            obj_display=f"支援効果/{g.name}[Lv{ri}]",
                            field=sk,
                            row_id=f"stage:{ri}",
                        )

    van_field_allow: dict[tuple[str, str], collections.Counter[str]] = {}

    def _get_van_field_counter(obj_lbl: str, van_row: gb.Row | None, field_name: str) -> collections.Counter[str]:
        ck = (obj_lbl, field_name)
        if ck not in van_field_allow:
            cnt: collections.Counter[str] = collections.Counter()
            if van_row is not None:
                vv = van_row.values.get(field_name)
                if isinstance(vv, (list, tuple)):
                    for elem in vv:
                        es = str(elem or "")
                        if es:
                            cnt[es] += 1
                elif vv:
                    cnt[str(vv)] += 1
            van_field_allow[ck] = cnt
        return van_field_allow[ck]

    def _check_ref(
        table_name: str,
        row_key: str,
        excel_row: int,
        obj_lbl: str,
        van_row: gb.Row | None,
        field_name: str,
        token: str,
        kind_lbl: str,
        target_kind: str,
        valid_set: set[str] | None,
        van_valid_set: set[str] | None,
        sentinels: frozenset[str] = frozenset({""}),
    ) -> None:
        if not token or token in sentinels or valid_set is None:
            return
        if token in valid_set:
            return
        was_valid_in_van = bool(van_valid_set is not None and token in van_valid_set)
        if not was_valid_in_van:
            vcnt = _get_van_field_counter(obj_lbl, van_row, field_name)
            if vcnt[token] > 0:
                vcnt[token] -= 1
                _emit_job_warn(
                    f"[原版原有] {rel} [{obj_lbl}] 字段「{field_name}」缺少{kind_lbl} {token}",
                    table=table_name,
                    row_key=row_key,
                    excel_row=excel_row,
                    obj_display=obj_lbl,
                    field=field_name,
                    token=token,
                    target_kind=target_kind,
                )
                return
        cat = mmpf.CAT_DELETED_REF if was_valid_in_van else mmpf.CAT_MISSING_REF
        _emit_job_err(
            f"{rel} [{obj_lbl}] 字段「{field_name}」引用了不存在的{kind_lbl}：{token}",
            category=cat,
            table=table_name,
            row_key=row_key,
            excel_row=excel_row,
            obj_display=obj_lbl,
            field=field_name,
            token=token,
            target_kind=target_kind,
        )

    for r in jt.rows:
        if not r.key:
            continue
        vr = van_jmap.get(r.key)
        er = int(getattr(r, "excel_row", 0) or 0)
        obj_lbl = f"兵種/{r.key}"
        for rf in jc.REF_FIELDS:
            val = r.values.get(rf)
            if not isinstance(val, str):
                _emit_job_err(
                    f"{rel} [{obj_lbl}] 字段「{rf}」引用值必须为字符串（收到 {val!r}）",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="兵種",
                    row_key=r.key,
                    excel_row=er,
                    obj_display=obj_lbl,
                    field=rf,
                    target_kind="JID",
                )
            else:
                _check_ref("兵種", r.key, er, obj_lbl, vr, rf, val, "兵种 JID", "JID", valid_jids, van_jids, mgs._JOB_SENTINELS)
        _check_ref(
            "兵種", r.key, er, obj_lbl, vr, "乗り物", str(r.values.get("乗り物", "") or ""),
            "坐骑 RID", "RID", valid_rids, van_rids, mgs._RIDE_SENTINELS,
        )
        _check_ref(
            "兵種", r.key, er, obj_lbl, vr, "支援効果", str(r.values.get("支援効果", "") or ""),
            "支援效果分组", "SUPPORT", valid_supports, van_supports,
        )
        for iid_f in ("CC必要アイテム", "CC表示武器"):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, iid_f, str(r.values.get(iid_f, "") or ""),
                "道具 IID", "IID", final_iids, van_iids, mgs._ITEM_SENTINELS,
            )
        for iid in (r.values.get("専用装備", []) or []):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, "専用装備", str(iid or ""),
                "专用装备 IID", "IID", final_iids, van_iids, mgs._ITEM_SENTINELS,
            )
        for sf, _slbl in jc.SKILL_ARRAY_FIELDS:
            for sid in (r.values.get(sf, []) or []):
                _check_ref(
                    "兵種", r.key, er, obj_lbl, vr, sf, str(sid or ""),
                    "特技 SID", "SID", final_sids, van_sids, mgs._SKILL_SENTINELS,
                )
        for pid in (r.values.get("CC禁止キャラ", []) or []):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, "CC禁止キャラ", str(pid or ""),
                "角色 PID", "PID", final_pids, van_pids,
            )

    if rt is not None:
        van_rmap = {r.key: r for r in van_rt.rows if r.key} if van_rt is not None else {}
        for rr in rt.rows:
            if not rr.key:
                continue
            vrr = van_rmap.get(rr.key)
            er = int(getattr(rr, "excel_row", 0) or 0)
            obj_lbl = f"乗り物/{rr.key}"
            _check_ref(
                "乗り物", rr.key, er, obj_lbl, vrr, "重複変換", str(rr.values.get("重複変換", "") or ""),
                "坐骑 RID", "RID", valid_rids, van_rids, mgs._RIDE_SENTINELS,
            )
            for rsf, _rslbl in jc.RIDE_SKILL_ARRAY_FIELDS:
                for sid in (rr.values.get(rsf, []) or []):
                    _check_ref(
                        "乗り物", rr.key, er, obj_lbl, vrr, rsf, str(sid or ""),
                        "特技 SID", "SID", final_sids, van_sids, mgs._SKILL_SENTINELS,
                    )

    return errors, warnings


def _conflict_hint_for_id(
    plan: MergePlan,
    choices: dict[str, str] | None,
    target_id: str,
) -> str:
    """Return an actionable hint naming re-selectable conflict(s) related to `target_id`."""
    if not target_id or not plan.conflicts:
        return ""
    hits: list[str] = []
    ch_map = choices or {}
    for cid, citem in plan.conflicts.items():
        if citem.table == RESOURCE_TABLE_NAME or citem.resource_meta is not None:
            continue
        matched = False
        if citem.row_key == target_id or citem.group == target_id:
            matched = True
        elif isinstance(citem.struct_meta, dict) and citem.struct_meta.get("raw_key") == target_id:
            matched = True
        elif isinstance(citem.dispos_meta, dict):
            dmeta = citem.dispos_meta
            for vdict in (dmeta.get("base_values"), dmeta.get("a_values"), dmeta.get("b_values")):
                if not isinstance(vdict, dict):
                    continue
                for fv in vdict.values():
                    if fv == target_id:
                        matched = True
                        break
                    if isinstance(fv, str) and target_id in [p.strip() for p in fv.split(",")]:
                        matched = True
                        break
                if matched:
                    break
            if not matched and dmeta.get("unit_kind") == mmd.DISPOS_UNIT_ROW:
                for skey in ("base_snapshot", "a_snapshot", "b_snapshot"):
                    snap = dmeta.get(skey)
                    if not isinstance(snap, dict):
                        continue
                    for fv in (snap.get("values") or {}).values():
                        if fv == target_id or (
                            isinstance(fv, str) and target_id in [p.strip() for p in fv.split(",")]
                        ):
                            matched = True
                            break
                    if matched:
                        break
        else:
            for v in (citem.base_val, citem.a_val, citem.b_val):
                if v == target_id or (isinstance(v, (list, tuple)) and target_id in v):
                    matched = True
                    break
                if isinstance(v, str) and target_id in [p.strip() for p in v.split(",")]:
                    matched = True
                    break
        if matched:
            cur = ch_map.get(cid, "未选")
            loc = f"{citem.rel_path} [{citem.table}/{citem.group or citem.row_key}]"
            if isinstance(citem.dispos_meta, dict):
                loc = f"{citem.rel_path} [{citem.table}/{citem.group}/行{citem.dispos_meta.get('excel_row')}]"
            if citem.field_display:
                loc += f"({citem.field_display})"
            hits.append(f"{loc}, 当前选择={cur}")
            if len(hits) >= 2:
                break
    if not hits:
        return ""
    return "（可改选冲突：" + "；".join(hits) + "）"


# ---------------------------------------------------------------------------
# Unified Confirmed Cross-File Reference & Companion Dependency Registry
# ---------------------------------------------------------------------------

_DEF_CATALOG_FILES: dict[str, tuple[str, ...]] = {
    "SID": ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
    "IID": ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
    "PID": ("Person.bin",),
    "JID": ("Job.bin",),
    "RID": ("Job.bin",),
    "LID": ("Legion.bin",),
    "REL_RID": ("Reliance.bin",),
    "SUPPORT": ("Job.bin",),
}

# Tuple of (file_names, table_name, fields, target_kind, ignore_self_key)
# Verified against real vanilla GameData/*.bin (zero false positives).
_CONFIRMED_REF_SPECS: tuple[tuple[tuple[str, ...], str, tuple[str, ...], str, bool], ...] = (
    # Item.bin / Item_P0.bin / Item_P1.bin
    (("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム", ("修理素材", "錬成先", "錬成素材", "変換先"), "IID", False),
    (
        ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
        "アイテム",
        ("使用スキル", "装備スキル", "所持スキル", "付与スキル", "解除スキル", "必要スキル", "禁止スキル"),
        "SID",
        False,
    ),
    (("Item.bin", "Item_P0.bin", "Item_P1.bin"), "店", ("アイテム", "交換対象"), "IID", False),
    (("Item.bin", "Item_P0.bin", "Item_P1.bin"), "抽選", ("アイテム",), "IID", False),
    # Job.bin (validated in _validate_job_bin_standalone; registered here so dependency & catalog maps stay in sync)
    (("Job.bin",), "兵種", tuple(jc.REF_FIELDS), "JID", False),
    (("Job.bin",), "兵種", ("CC必要アイテム", "CC表示武器", "専用装備"), "IID", False),
    (("Job.bin",), "兵種", tuple(sf for sf, _ in jc.SKILL_ARRAY_FIELDS), "SID", False),
    (("Job.bin",), "兵種", ("CC禁止キャラ",), "PID", False),
    (("Job.bin",), "兵種", ("乗り物",), "RID", False),
    (("Job.bin",), "兵種", ("支援効果",), "SUPPORT", False),
    (("Job.bin",), "乗り物", tuple(sf for sf, _ in jc.RIDE_SKILL_ARRAY_FIELDS), "SID", False),
    # Person.bin
    (("Person.bin",), "個人", ("兵種", "前期デフォルト兵種", "後期デフォルト兵種"), "JID", False),
    (("Person.bin",), "個人", ("初期アイテム", "落下アイテム", "落下アイテム3部", "固有アイテム", "強制魔法", "除外魔法"), "IID", False),
    (("Person.bin",), "個人", ("アセット流用", "オリジナル"), "PID", False),
    (("Person.bin",), "個人", ("強制スキル", "除外スキル", "強制戦技", "除外戦技"), "SID", False),
    (("Person.bin",), "個人", ("自動騎乗",), "RID", False),
    (("Person.bin",), "個人", ("支援関係",), "REL_RID", False),
    (("Person.bin",), "難易度差分", ("障壁アイテム", "障壁アイテム#2", "障壁アイテム#3"), "IID", False),
    (("Person.bin",), "難易度差分", ("初期スキル", "潜在スキル", "初期スキル#2", "潜在スキル#2", "初期スキル#3", "潜在スキル#3"), "SID", False),
    (("Person.bin",), "おまかせ装備", ("個人",), "PID", False),
    (("Person.bin",), "おまかせ装備", ("専用装備",), "IID", False),
    # Reliance.bin (PIDs + confirmed scout/drink IIDs)
    (("Reliance.bin",), "特殊支援", ("対象１", "対象２"), "PID", False),
    (("Reliance.bin",), "支援会話", ("対象１", "対象２", "いずれか加入"), "PID", False),
    (("Reliance.bin",), "連携掛合", ("話者", "対象"), "PID", False),
    (("Reliance.bin",), "スカウト", ("必要アイテム",), "IID", False),
    (("Reliance.bin",), "トビヤススカウト", ("渡す飲み物",), "IID", False),
    # Skill.bin / Skill_P0.bin / Skill_P1.bin
    (
        ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
        "スキル",
        (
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
        ),
        "SID",
        True,
    ),
    (("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル", ("強制装備", "強化素材", "伝授素材"), "IID", False),
    (("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル", ("召喚対象",), "PID", False),
    (("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "加護", ("レベル１", "レベル２", "レベル３"), "SID", False),
    # Legion.bin
    (("Legion.bin",), "軍団兵", ("計略", "追加スキル"), "SID", False),
    (("Legion.bin",), "軍団兵", ("装備",), "IID", False),
    # Costume.bin
    (("Costume.bin",), "衣装制限", ("禁止スキル",), "SID", False),
    (("Costume.bin",), "衣装制限", ("禁止キャラ",), "PID", False),
    (("Costume.bin",), "衣装制限", ("禁止兵種",), "JID", False),
    # Growth.bin
    (("Growth.bin",), "技能習得", ("スキル",), "SID", False),
    (("Growth.bin",), "自動成長兵種判定", ("兵種",), "JID", False),
    (("Growth.bin",), "自動成長兵種判定", ("限定対象",), "PID", False),
    (
        ("Growth.bin",),
        "自動成長付与アイテム",
        ("技能レベルS", "技能レベルA", "技能レベルB", "技能レベルC", "技能レベルD", "技能レベルE"),
        "IID",
        False,
    ),
    (("Growth.bin",), "自動成長主人公付与アイテム", ("個人",), "PID", False),
    (("Growth.bin",), "自動成長主人公付与アイテム", ("条件付き付与", "無条件付与"), "IID", False),
    (("Growth.bin",), "2部支給アイテム", ("アイテム",), "IID", False),
)

# Confirmed Dispos/*.bin::配置 AI behavior -> argument ref specs:
# (action_field, arg_field, behavior_name) -> (target_kind, comma_slot_index)
# Verified against all vanilla GameData/Dispos/*.bin (100% match rate, 0 false positives).
_DISPOS_AI_ARG_SPECS: dict[tuple[str, str, str], tuple[str, int]] = {
    ("攻撃", "攻撃引数", "AI_AT_Clan"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_ClanOnly"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_ExcludePerson"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_Leda_SC00_05"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_Person"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_PersonOnly"): ("PID", 0),
    ("攻撃", "攻撃引数", "AI_AT_ItemHolder"): ("IID", 0),
    ("攻撃", "攻撃引数", "AI_AT_ItemUseToAttack"): ("IID", 0),
    ("攻撃", "攻撃引数", "AI_AT_LedaArtsAttack"): ("SID", 2),
    ("移動", "移動引数", "AI_MV_AttackPersonOnly"): ("PID", 0),
    ("移動", "移動引数", "AI_MV_Clan"): ("PID", 0),
    ("移動", "移動引数", "AI_MV_Person"): ("PID", 0),
    ("移動", "移動引数", "AI_MV_PersonOrAgitation"): ("PID", 0),
    ("移動", "移動引数", "AI_MV_Person_SCXX_04"): ("PID", 0),
    ("移動", "移動引数", "AI_MV_ItemHolder"): ("IID", 0),
}


def _iter_dispos_ai_arg_refs_detailed(row: gb.Row) -> list[tuple[str, str, str, int, str, str]]:
    """Extract confirmed `(action_field, behavior_name, arg_field, slot_idx, target_kind, token)` refs."""
    out: list[tuple[str, str, str, int, str, str]] = []
    for act_f, arg_f in (("攻撃", "攻撃引数"), ("移動", "移動引数")):
        act = str(row.values.get(act_f, "") or "").strip()
        arg = str(row.values.get(arg_f, "") or "").strip()
        if not act or not arg:
            continue
        spec = _DISPOS_AI_ARG_SPECS.get((act_f, arg_f, act))
        if spec is None:
            continue
        target_kind, slot_idx = spec
        parts = [p.strip() for p in arg.split(",")]
        if slot_idx < len(parts):
            tok = parts[slot_idx]
            if not tok:
                continue
            if target_kind == "PID" and tok in _PERSON_SENTINELS:
                continue
            if target_kind == "IID" and tok in mgs._ITEM_SENTINELS:
                continue
            if target_kind == "SID" and tok in mgs._SKILL_SENTINELS:
                continue
            out.append((act_f, act, arg_f, slot_idx, target_kind, tok))
    return out


def _iter_dispos_ai_arg_refs(row: gb.Row) -> list[tuple[str, str, str]]:
    """Extract confirmed `(arg_field, target_kind, token)` refs from a `Dispos/*.bin::配置` row."""
    return [(arg_f, tk, tok) for _af, _an, arg_f, _si, tk, tok in _iter_dispos_ai_arg_refs_detailed(row)]


def _build_companion_dep_map() -> dict[str, tuple[str, ...]]:
    """Derive bidirectional companion BIN dependencies directly from `_DEF_CATALOG_FILES` & `_CONFIRMED_REF_SPECS`."""
    deps: dict[str, set[str]] = {}
    for catalog_files in _DEF_CATALOG_FILES.values():
        for fn in catalog_files:
            src_low = f"gamedata/{fn}".lower()
            for peer in catalog_files:
                if peer != fn:
                    deps.setdefault(src_low, set()).add(f"GameData/{peer}")
    for ref_files, _tbl, _flds, target_kind, _ign in _CONFIRMED_REF_SPECS:
        def_files = _DEF_CATALOG_FILES.get(target_kind, ())
        for rfn in ref_files:
            r_low = f"gamedata/{rfn}".lower()
            for dfn in def_files:
                if dfn != rfn:
                    deps.setdefault(r_low, set()).add(f"GameData/{dfn}")
        for dfn in def_files:
            d_low = f"gamedata/{dfn}".lower()
            for rfn in ref_files:
                if rfn != dfn:
                    deps.setdefault(d_low, set()).add(f"GameData/{rfn}")
    return {k: tuple(sorted(v)) for k, v in deps.items()}


def _target_kind_touched_files(target_kind: str) -> set[str]:
    """Return lowercase `gamedata/...` paths that define or reference `target_kind`."""
    out = {f"gamedata/{fn}".lower() for fn in _DEF_CATALOG_FILES.get(target_kind, ())}
    for ref_files, _tbl, _flds, tk, _ign in _CONFIRMED_REF_SPECS:
        if tk == target_kind:
            out.update(f"gamedata/{fn}".lower() for fn in ref_files)
    return out


def _iter_str_tokens(val: Any) -> list[str]:
    """Recursively extract non-empty string tokens from scalar, 1D, or 2D list/tuple values."""
    out: list[str] = []
    if isinstance(val, str):
        if val:
            out.append(val)
    elif isinstance(val, (list, tuple)):
        for elem in val:
            out.extend(_iter_str_tokens(elem))
    return out


def _iter_table_row_ref_entries_structured(
    tbl: gb.Table,
    fields: tuple[str, ...],
    sentinels: frozenset[str],
    *,
    ignore_self_key: bool = False,
) -> list[tuple[str, str, str, int, str, str, str, str, tuple[str, ...]]]:
    """Return `[(table_name, group_name, row_key, excel_row, obj_label, field, token, scope, allowance_key), ...]`."""
    out: list[tuple[str, str, str, int, str, str, str, str, tuple[str, ...]]] = []

    def _rows_have_unique_keys(rows: list[gb.Row]) -> bool:
        keys = [r.key for r in rows]
        return bool(keys) and all(bool(k) for k in keys) and len(set(keys)) == len(keys)

    def _rows_have_unique_erows(rows: list[gb.Row]) -> bool:
        erows = [int(getattr(r, "excel_row", 0) or 0) for r in rows]
        return bool(erows) and all(e > 0 for e in erows) and len(set(erows)) == len(erows)

    def _emit_rows(scope: str, group_name: str, rows: list[gb.Row], is_grouped: bool) -> None:
        use_key = (not is_grouped) and _rows_have_unique_keys(rows)
        use_erow = (not use_key) and _rows_have_unique_erows(rows)
        for idx, r in enumerate(rows):
            obj = f"{scope}[#{idx}]" if is_grouped else f"{scope}/{r.key or f'#{idx}'}"
            er_val = int(getattr(r, "excel_row", 0) or 0)
            if use_key:
                apfx: tuple[str, ...] = ("key", scope, r.key)
            elif use_erow:
                apfx = ("erow", scope, str(er_val))
            else:
                apfx = ("scope", scope)
            self_k = r.key if ignore_self_key else ""
            for fld in fields:
                for tok_s in _iter_str_tokens(r.values.get(fld)):
                    if tok_s not in sentinels and (not self_k or tok_s != self_k):
                        out.append((tbl.name, group_name, str(r.key or ""), er_val, obj, fld, tok_s, scope, apfx + (fld, tok_s)))

    if tbl.kind == 2:
        for grp in tbl.groups:
            _emit_rows(f"{tbl.name}/{grp.name}", grp.name, grp.rows, True)
    else:
        _emit_rows(tbl.name, "", tbl.rows, False)
    return out


def _iter_table_row_ref_entries(
    tbl: gb.Table,
    fields: tuple[str, ...],
    sentinels: frozenset[str],
    *,
    ignore_self_key: bool = False,
) -> list[tuple[str, str, str, str, tuple[str, ...]]]:
    """Return `[(obj_label, field, token, scope, allowance_key), ...]` for a flat or grouped table."""
    return [
        (obj, fld, tok_s, scope, ak)
        for _tn, _gn, _rk, _er, obj, fld, tok_s, scope, ak in _iter_table_row_ref_entries_structured(
            tbl, fields, sentinels, ignore_self_key=ignore_self_key
        )
    ]


def _collect_terrain_tid_refs_structured(
    expected: mmt.ExpectedTerrain,
    *,
    modified_out_of_view_slots: tuple[tuple[str, int], ...] = (),
    include_all_out_of_view: bool = False,
) -> list[tuple[str, str, str, str, str]]:
    """Return `[(scope_group_key, row_id, layer, location_label, tid), ...]` without regex parsing."""
    refs: list[tuple[str, str, str, str, str]] = []
    mod_oov_set = set(modified_out_of_view_slots)
    w, h, stride = expected.width, expected.height, expected.stride

    for layer in mmt._LAYERS:
        layer_disp = mmt._LAYER_LABELS[layer]
        arr = expected.layer_array(layer)
        for idx, tid in enumerate(arr):
            if not tid:
                continue
            if mmt._is_visible_index(idx, w, h, stride):
                x, z = idx % stride, idx // stride
                refs.append(("base", f"cell:{x},{z}", layer, f"基础图 ({x},{z}) {layer_disp}", tid))
            elif include_all_out_of_view or (layer, idx) in mod_oov_set:
                refs.append(("base", f"slot:{idx}", layer, f"基础图 显示区外槽位 #{idx} {layer_disp}", tid))

    for sm_name in sorted(expected.submaps):
        sm = expected.submaps[sm_name]
        for layer in mmt._LAYERS:
            layer_disp = mmt._LAYER_LABELS[layer]
            lmap = sm.layer_map(layer)
            for coord in sorted(lmap, key=lambda c: (c[1], c[0])):
                tid = str(lmap[coord]["tid"])
                if tid:
                    x, z = coord[0], coord[1]
                    refs.append((f"sub:{sm_name}", f"cell:{x},{z}", layer, f"子地图 {sm_name} ({x},{z}) {layer_disp}", tid))
    return refs


def _resolve_system_icon_tex_names_best_effort(
    plan: MergePlan,
    staged_bytes: dict[str, bytes] | None = None,
) -> tuple[frozenset[str] | None, frozenset[str] | None, str | None]:
    """Lookup vanilla & final `Layout/Textures/Icon_System.arc.zst` names; never mask a corrupt override with vanilla."""
    van_sys_names: frozenset[str] | None = None
    van_sys_p = find_vanilla_file(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        mmi.ICON_SYSTEM_ARC_REL,
    )
    if (van_sys_p is None or not van_sys_p.is_file()) and plan.romfs_root is not None:
        cand = Path(plan.romfs_root) / mmi.ICON_SYSTEM_ARC_REL
        if cand.is_file():
            van_sys_p = cand
    if van_sys_p is not None and van_sys_p.is_file():
        try:
            van_sys_names = frozenset(
                mmi.build_tex_names_from_archive(
                    van_sys_p.read_bytes(), mmi.ICON_SYSTEM_ARC_REL, "原版系统图标"
                )
            )
        except Exception:
            van_sys_names = None

    fin_sys_names = van_sys_names
    fin_sys_error: str | None = None
    if staged_bytes:
        sys_key = _find_rel_by_lower(staged_bytes, mmi.ICON_SYSTEM_ARC_REL.lower())
        if sys_key is not None:
            try:
                fin_sys_names = frozenset(
                    mmi.build_tex_names_from_archive(
                        staged_bytes[sys_key], mmi.ICON_SYSTEM_ARC_REL, "最终系统图标"
                    )
                )
            except Exception as exc:
                fin_sys_names = None
                fin_sys_error = (
                    f"{sys_key} 最终覆盖的系统图标包解析失败（{exc}），无法继续作为技能图标回退集"
                )

    return van_sys_names, fin_sys_names, fin_sys_error


def validate_merged_outputs_standalone(
    plan: MergePlan,
    final_bins: dict[str, tuple[bytes, gb.BinFile]],
    *,
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]] | None = None,
    staged_icons: dict[str, tuple[mmi.IconBuildResult, Path | None]] | None = None,
    staged_bytes: dict[str, bytes] | None = None,
    msbt_warnings: list[tuple[str, str]] | None = None,
    warning_details_out: list[str] | None = None,
    vanilla_bins: dict[str, gb.BinFile] | None = None,
    choices: dict[str, str] | None = None,
    abandoned_ids: dict[str, set[str]] | None = None,
    unserializable_bins: dict[str, tuple[gb.BinFile, str]] | None = None,
    diagnostics_out: list[mmpf.PreflightIssue] | None = None,
    raise_on_error: bool = True,
) -> list[str]:
    """Validate final merged `.bin` files and cross-file references with zero open editor sessions."""
    errors: list[str] = []
    warnings: list[str] = []
    abandoned = abandoned_ids or {}
    unser_map = unserializable_bins or {}
    ch_map = choices or {}
    c_index = mmpf.PlanConflictIndex(plan)
    diag_seq = [0]

    def _emit_diag(
        *,
        category: str,
        severity: str,
        rel_path: str,
        reason: str,
        table: str = "",
        group: str = "",
        object_key: str = "",
        object_display: str = "",
        field: str = "",
        field_display: str = "",
        raw_ref_value: str = "",
        target_kind: str = "",
        suggestion: str = "",
        candidate_conflict_ids: tuple[str, ...] = (),
        locate_file_path: str = "",
        inherited_source: bool = False,
        inherited_note: str = "",
        export_line: str = "",
    ) -> None:
        if diagnostics_out is None:
            return
        diag_seq[0] += 1
        valid_cids = tuple(cid for cid in candidate_conflict_ids if cid in plan.conflicts)
        diagnostics_out.append(
            mmpf.PreflightIssue(
                issue_id=f"val:{diag_seq[0]}:{category}",
                category=category,
                severity=severity,
                stage=mmpf.STAGE_VALIDATION,
                rel_path=rel_path,
                reason=reason,
                table=table,
                group=group,
                object_key=object_key,
                object_display=object_display or object_key,
                field=field,
                field_display=field_display or _FIELD_ZH_LABELS.get(field, field),
                raw_ref_value=raw_ref_value,
                target_kind=target_kind,
                suggestion=suggestion,
                candidate_conflict_ids=valid_cids,
                locate_file_path=locate_file_path or rel_path,
                inherited_source=inherited_source,
                inherited_note=inherited_note,
                current_choices=c_index.choices_snapshot(valid_cids, ch_map),
                export_line=export_line or reason,
            )
        )

    def _hint_for_cids(cids: tuple[str, ...]) -> str:
        return mmpf.format_conflict_hint(cids, plan, ch_map)

    def _hint(tid: str) -> str:
        return _conflict_hint_for_id(plan, ch_map, tid)

    def _sugg_for_cids(cids: tuple[str, ...], *, inherited: bool = False, target_kind: str = "") -> str:
        if cids:
            if len(cids) > 1:
                return f"存在 {len(cids)} 个可改选冲突候选，请在定位时逐一选择并核对。"
            return "可点击「定位」跳回对应冲突改选其他来源或恢复原版后重检。"
        if inherited:
            return "此引用位于未在本批修改的原版继承文件中，请核对被删除/放弃定义的决策或源 Mod。"
        if target_kind:
            return f"请确认目标 {target_kind} 定义在最终合并结果中存在，或修正源 Mod 中的引用。"
        return "请检查对应源文件或冲突决策后重新预检。"

    # 1. Binary container & scalar range verification
    parsed_map: dict[str, gb.BinFile] = {}
    for rel_path, (blob, bf) in sorted(final_bins.items()):
        try:
            mt.verify_raw_bin_bytes(blob)
            reparsed = gb.read_bin(blob)
        except Exception as exc:
            line = f"{rel_path} 二进制格式校验失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_BIN_FORMAT,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=line,
                suggestion="请检查源 Mod 对应 BIN 文件是否损坏或包含非法指针。",
                export_line=line,
            )
            continue
        parsed_map[rel_path] = reparsed
        r_viol = mgs._describe_bin_range_violation(reparsed, rel_path)
        if r_viol:
            errors.append(r_viol)
            _emit_diag(
                category=mmpf.CAT_BIN_RANGE,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=r_viol,
                suggestion="请检查数值字段是否超出二进制存储范围。",
                export_line=r_viol,
            )

    for rel_path, (cand_bf, _werr) in sorted(unser_map.items()):
        if rel_path not in parsed_map:
            parsed_map[rel_path] = cand_bf

    # 2. Growth.bin duplicate category check (case-insensitive logical path match)
    growth_rel_key = _find_rel_by_lower(parsed_map, "gamedata/growth.bin")
    growth_bf = parsed_map.get(growth_rel_key) if growth_rel_key is not None else None
    if growth_bf is not None and growth_rel_key is not None:
        g_dups = ma.validate_growth_list_categories(growth_bf)
        for d in g_dups:
            grp_name = str(d.get("group") or "")
            row_val = str(d.get("row") or "")
            line = (
                f"{growth_rel_key} [成長リスト/{grp_name}] 字段「カテゴリ」存在重复类别：{row_val} (x{d['count']})"
            )
            errors.append(line)
            cids = c_index.find_bin_group_field_conflicts(growth_rel_key, "成長リスト", grp_name, "カテゴリ", cat_val=row_val)
            _emit_diag(
                category=mmpf.CAT_GROWTH_DUPLICATE,
                severity=mmpf.SEV_ERROR,
                rel_path=growth_rel_key,
                table="成長リスト",
                group=grp_name,
                object_key=row_val,
                object_display=f"成長リスト/{grp_name}",
                field="カテゴリ",
                raw_ref_value=row_val,
                reason=line,
                candidate_conflict_ids=cids,
                suggestion=_sugg_for_cids(cids),
                export_line=line,
            )

    # 3. Person.bin + Reliance.bin coordinated post-merge integrity (with all conflicts resolved)
    view = _MergedLayeredView(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        parsed_map,
        preloaded_vanilla_bins=vanilla_bins,
    )

    def _resolve_effective_strict(gd_rel: str, *, context: str) -> gb.BinFile | None:
        rel_low = f"gamedata/{gd_rel}".lower()
        if rel_low in view._final_by_low:
            return view._final_by_low[rel_low]
        try:
            return view.resolve_vanilla_bin_strict(gd_rel)
        except MergeValidationError as exc:
            line = f"{context}失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_COMPANION_DEP,
                severity=mmpf.SEV_ERROR,
                rel_path=f"GameData/{gd_rel}",
                reason=line,
                suggestion="请检查依赖 BIN 文件是否存在或可正常解析。",
                export_line=line,
            )
            return None

    def _resolve_vanilla_strict(gd_rel: str, *, context: str) -> gb.BinFile | None:
        try:
            return view.resolve_vanilla_bin_strict(gd_rel)
        except MergeValidationError as exc:
            line = f"{context}失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_COMPANION_DEP,
                severity=mmpf.SEV_ERROR,
                rel_path=f"GameData/{gd_rel}",
                reason=line,
                suggestion="请检查原版基线依赖 BIN 文件是否完整。",
                export_line=line,
            )
            return None

    def _resolve_table_ids_strict(
        filenames: tuple[str, ...],
        table_name: str,
        *,
        vanilla_only: bool = False,
        context: str = "",
    ) -> set[str] | None:
        ids: set[str] = set()
        found = False
        for fn in filenames:
            bf = (
                _resolve_vanilla_strict(fn, context=context)
                if vanilla_only
                else _resolve_effective_strict(fn, context=context)
            )
            if bf is None:
                continue
            found = True
            tbl = bf.table(table_name)
            if tbl is not None:
                ids.update(r.key for r in tbl.rows if r.key)
        return ids if found else None

    p_parsed_key = _find_rel_by_lower(parsed_map, "gamedata/person.bin")
    r_parsed_key = _find_rel_by_lower(parsed_map, "gamedata/reliance.bin")
    if p_parsed_key is not None or r_parsed_key is not None:
        van_p_bf = _resolve_vanilla_strict("Person.bin", context="校验 Person.bin 原版基线")
        van_r_bf = _resolve_vanilla_strict("Reliance.bin", context="校验 Reliance.bin 原版基线")
        if van_p_bf is not None:
            if p_parsed_key is not None and p_parsed_key in final_bins:
                p_blob = final_bins[p_parsed_key][0]
            else:
                vp_disk = find_vanilla_file(
                    plan.vanilla_root, plan.vanilla_gamedata, "GameData/Person.bin", van_index=view._van_index
                )
                p_blob = vp_disk.read_bytes() if (vp_disk is not None and vp_disk.is_file()) else gb.write_bin(van_p_bf)
            r_blob = (
                final_bins[r_parsed_key][0]
                if (r_parsed_key is not None and r_parsed_key in final_bins)
                else None
            )
            p_err_rel = p_parsed_key or "GameData/Person.bin"
            r_err_rel = r_parsed_key or "GameData/Reliance.bin"
            pb_list, rb_list = _check_person_reliance_post_integrity(
                van_p_bf,
                p_blob,
                van_r_bf,
                r_blob,
                person_conflict_fields=set(),
            )
            for rkey, reason in pb_list:
                cids = c_index.find_bin_ref_conflicts(p_err_rel, "個人", "", rkey, 0, "", target_kind="PID", raw_ref=rkey)
                if not cids:
                    cids = c_index.find_def_catalog_conflicts("PID", rkey)
                hint_s = _hint_for_cids(cids) if cids else _hint(rkey)
                line = f"{p_err_rel} [{rkey}] {reason}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_PERSON_RELIANCE,
                    severity=mmpf.SEV_ERROR,
                    rel_path=p_err_rel,
                    table="個人",
                    object_key=rkey,
                    object_display=f"個人/{rkey}",
                    raw_ref_value=rkey,
                    target_kind="PID",
                    reason=reason,
                    candidate_conflict_ids=cids,
                    suggestion=_sugg_for_cids(cids),
                    export_line=line,
                )
            for rkey, reason in rb_list:
                cids = c_index.find_bin_ref_conflicts(r_err_rel, "支援一覧", "", rkey, 0, "", target_kind="REL_RID", raw_ref=rkey)
                if not cids:
                    cids = c_index.find_def_catalog_conflicts("REL_RID", rkey)
                hint_s = _hint_for_cids(cids) if cids else _hint(rkey)
                line = f"{r_err_rel} [{rkey}] {reason}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_PERSON_RELIANCE,
                    severity=mmpf.SEV_ERROR,
                    rel_path=r_err_rel,
                    table="支援一覧",
                    object_key=rkey,
                    object_display=f"支援一覧/{rkey}",
                    raw_ref_value=rkey,
                    target_kind="REL_RID",
                    reason=reason,
                    candidate_conflict_ids=cids,
                    suggestion=_sugg_for_cids(cids),
                    export_line=line,
                )

    # 4. Layered final vs vanilla ID catalogs (derived from unified ref registry; strict on corrupt present files)
    plan_lower = {k.lower() for k in plan.files}
    parsed_lower_init = {k.lower() for k in parsed_map}
    touched_lower = plan_lower | parsed_lower_init
    dispos_touched = any(mmd.is_dispos_rel_path(k) for k in touched_lower)
    dispos_ref_touched = any(_is_dispos_bin(k) for k in touched_lower)

    if dispos_touched:
        for comp_rel, req_tbls in _DISPOS_COMPANION_SPECS:
            vp_chk, dep_err = _resolve_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, comp_rel
            )
            if dep_err is not None:
                line = f"核验 Dispos 引用依赖失败：{dep_err}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=comp_rel,
                    reason=line,
                    suggestion="请确认原版基线中的 Dispos 伴随依赖文件完整且路径合法。",
                    export_line=line,
                )
                continue
            comp_name = Path(comp_rel).name
            eff_c_bf = _resolve_effective_strict(comp_name, context=f"校验 Dispos 有效依赖 {comp_rel}")
            if eff_c_bf is not None:
                miss_eff = [tn for tn in req_tbls if eff_c_bf.table(tn) is None]
                if miss_eff:
                    line = f"Dispos 有效依赖 {comp_rel} 缺少必要定义表：{miss_eff}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=comp_rel,
                        reason=line,
                        suggestion="请检查合并结果或源 Mod 中对应依赖表的结构。",
                        export_line=line,
                    )
            if vp_chk is not None:
                van_c_bf = _resolve_vanilla_strict(comp_name, context=f"校验 Dispos 原版依赖 {comp_rel}")
                if van_c_bf is not None:
                    miss_van = [tn for tn in req_tbls if van_c_bf.table(tn) is None]
                    if miss_van:
                        line = f"Dispos 原版依赖 {comp_rel} 缺少必要定义表：{miss_van}"
                        errors.append(line)
                        _emit_diag(
                            category=mmpf.CAT_COMPANION_DEP,
                            severity=mmpf.SEV_ERROR,
                            rel_path=comp_rel,
                            reason=line,
                            suggestion="请检查原版基线中对应依赖表的结构。",
                            export_line=line,
                        )

    need_sids = bool(touched_lower & _target_kind_touched_files("SID")) or dispos_ref_touched or bool(abandoned.get("SID"))
    need_iids = bool(touched_lower & _target_kind_touched_files("IID")) or dispos_ref_touched or bool(abandoned.get("IID"))
    need_pids = bool(touched_lower & _target_kind_touched_files("PID")) or dispos_ref_touched or bool(abandoned.get("PID"))
    need_jids = bool(touched_lower & _target_kind_touched_files("JID")) or bool(abandoned.get("JID")) or bool(abandoned.get("SUPPORT"))

    final_sids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["SID"], "スキル", context="读取有效特技定义"
    ) if need_sids else view.resolve_table_ids(_DEF_CATALOG_FILES["SID"], "スキル")
    van_sids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["SID"], "スキル", vanilla_only=True, context="读取原版特技定义"
    ) if need_sids else view.resolve_table_ids(_DEF_CATALOG_FILES["SID"], "スキル", vanilla_only=True)

    final_iids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["IID"], "アイテム", context="读取有效道具定义"
    ) if need_iids else view.resolve_table_ids(_DEF_CATALOG_FILES["IID"], "アイテム")
    van_iids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["IID"], "アイテム", vanilla_only=True, context="读取原版道具定义"
    ) if need_iids else view.resolve_table_ids(_DEF_CATALOG_FILES["IID"], "アイテム", vanilla_only=True)

    final_pids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["PID"], "個人", context="读取有效角色定义"
    ) if need_pids else view.resolve_table_ids(_DEF_CATALOG_FILES["PID"], "個人")
    van_pids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["PID"], "個人", vanilla_only=True, context="读取原版角色定义"
    ) if need_pids else view.resolve_table_ids(_DEF_CATALOG_FILES["PID"], "個人", vanilla_only=True)

    final_jids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["JID"], "兵種", context="读取有效兵种定义"
    ) if need_jids else view.resolve_table_ids(_DEF_CATALOG_FILES["JID"], "兵種")
    van_jids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["JID"], "兵種", vanilla_only=True, context="读取原版兵种定义"
    ) if need_jids else view.resolve_table_ids(_DEF_CATALOG_FILES["JID"], "兵種", vanilla_only=True)

    final_rids = _resolve_table_ids_strict(
        ("Job.bin",), "乗り物", context="读取有效坐骑定义"
    ) if dispos_touched else view.resolve_table_ids(("Job.bin",), "乗り物")
    van_rids = _resolve_table_ids_strict(
        ("Job.bin",), "乗り物", vanilla_only=True, context="读取原版坐骑定义"
    ) if dispos_touched else view.resolve_table_ids(("Job.bin",), "乗り物", vanilla_only=True)
    final_legion_ids = _resolve_table_ids_strict(
        ("Legion.bin",), "軍団兵", context="读取有效军团兵定义"
    ) if dispos_touched else view.resolve_table_ids(("Legion.bin",), "軍団兵")
    van_legion_ids = _resolve_table_ids_strict(
        ("Legion.bin",), "軍団兵", vanilla_only=True, context="读取原版军团兵定义"
    ) if dispos_touched else view.resolve_table_ids(("Legion.bin",), "軍団兵", vanilla_only=True)
    final_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧")
    van_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧", vanilla_only=True)

    deleted_pids = (van_pids - final_pids) if (van_pids is not None and final_pids is not None) else set()
    deleted_iids = (van_iids - final_iids) if (van_iids is not None and final_iids is not None) else set()
    deleted_jids = (van_jids - final_jids) if (van_jids is not None and final_jids is not None) else set()
    deleted_sids = (van_sids - final_sids) if (van_sids is not None and final_sids is not None) else set()
    deleted_rids = (van_rids - final_rids) if (van_rids is not None and final_rids is not None) else set()
    deleted_lids = (van_legion_ids - final_legion_ids) if (van_legion_ids is not None and final_legion_ids is not None) else set()
    deleted_rel_rids = (van_rel_rids - final_rel_rids) if (van_rel_rids is not None and final_rel_rids is not None) else set()

    # 5. Standalone Job.bin validation (triggers on Job/catalog touch OR deleted/abandoned refs)
    job_related_changed = bool(touched_lower & {
        "gamedata/job.bin", "gamedata/skill.bin", "gamedata/skill_p0.bin", "gamedata/skill_p1.bin",
        "gamedata/item.bin", "gamedata/item_p0.bin", "gamedata/item_p1.bin", "gamedata/person.bin",
    }) or bool(
        deleted_sids or deleted_iids or deleted_pids or deleted_jids
        or abandoned.get("SID") or abandoned.get("IID") or abandoned.get("PID") or abandoned.get("JID") or abandoned.get("SUPPORT")
    )
    if job_related_changed:
        final_job_bf = _resolve_effective_strict("Job.bin", context="校验 Job.bin 引用完整性")
        van_job_bf = _resolve_vanilla_strict("Job.bin", context="读取原版 Job.bin")
        if final_job_bf is not None:
            job_inherited = "gamedata/job.bin" not in parsed_lower_init
            j_diags: list[dict[str, Any]] = []
            j_errs, j_warns = _validate_job_bin_standalone(
                final_job_bf,
                van_job_bf,
                final_sids=final_sids,
                van_sids=van_sids,
                final_iids=final_iids,
                van_iids=van_iids,
                final_pids=final_pids,
                van_pids=van_pids,
                diag_records_out=j_diags,
            )
            for jd in j_diags:
                je = str(jd["message"])
                tok = str(jd["token"] or "")
                tkind = str(jd["target_kind"] or "")
                if jd["severity"] == mmpf.SEV_WARNING:
                    _emit_diag(
                        category=str(jd["category"]),
                        severity=mmpf.SEV_WARNING,
                        rel_path=str(jd["rel_path"]),
                        table=str(jd["table"]),
                        group=str(jd["group"]),
                        object_key=str(jd["row_key"]),
                        object_display=str(jd["obj_display"]),
                        field=str(jd["field"]),
                        raw_ref_value=tok,
                        target_kind=tkind,
                        reason=je,
                        inherited_source=job_inherited,
                        inherited_note="原版 Job.bin 已存在的历史缺失引用（不阻断导出）。",
                        suggestion="原版原有缺失引用，仅作提示。",
                        export_line=je,
                    )
                    continue
                cids = c_index.find_bin_ref_conflicts(
                    str(jd["rel_path"]),
                    str(jd["table"]),
                    str(jd["group"]),
                    str(jd["row_key"]),
                    int(jd["excel_row"] or 0),
                    str(jd["field"]),
                    row_id=str(jd.get("row_id") or ""),
                    target_kind=tkind,
                    raw_ref=tok,
                )
                hint_s = _hint_for_cids(cids) if cids else ""
                line = f"{je}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=str(jd["category"]),
                    severity=mmpf.SEV_ERROR,
                    rel_path=str(jd["rel_path"]),
                    table=str(jd["table"]),
                    group=str(jd["group"]),
                    object_key=str(jd["row_key"]),
                    object_display=str(jd["obj_display"]),
                    field=str(jd["field"]),
                    raw_ref_value=tok,
                    target_kind=tkind,
                    reason=je,
                    candidate_conflict_ids=cids,
                    inherited_source=job_inherited,
                    inherited_note=("引用来自未在本批修改的原版 Job.bin。" if job_inherited else ""),
                    suggestion=_sugg_for_cids(cids, inherited=job_inherited, target_kind=tkind),
                    export_line=line,
                )
            warnings.extend(j_warns)

    # If a BIN failed write_bin due to unresolvable ref (e.g. Job.bin ref field), keep fallback error if none emitted
    for rel_path, (_cand_bf, werr) in sorted(unser_map.items()):
        if not any(rel_path in e for e in errors):
            line = f"{rel_path} 内部指针引用无效，无法序列化：{werr}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_BIN_SERIALIZE,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=line,
                suggestion="请检查该文件内被删除或无效的内部引用。",
                export_line=line,
            )

    # 6. Unified confirmed cross-file reference validation (Item*, Person, Reliance, Skill*, Legion, Costume, Growth)
    _catalog_by_kind: dict[str, tuple[set[str] | None, set[str] | None, set[str], frozenset[str], str]] = {
        "SID": (final_sids, van_sids, deleted_sids, mgs._SKILL_SENTINELS, "特技 SID"),
        "IID": (final_iids, van_iids, deleted_iids, mgs._ITEM_SENTINELS, "道具 IID"),
        "PID": (final_pids, van_pids, deleted_pids, _PERSON_SENTINELS, "角色 PID"),
        "JID": (final_jids, van_jids, deleted_jids, mgs._JOB_SENTINELS, "兵种 JID"),
        "RID": (final_rids, van_rids, deleted_rids, mgs._RIDE_SENTINELS, "坐骑 RID"),
        "REL_RID": (final_rel_rids, van_rel_rids, deleted_rel_rids, mgs._RIDE_SENTINELS, "支援矩阵 RID"),
    }

    eff_bin_cache: dict[str, gb.BinFile | None] = {}
    van_bin_cache: dict[str, gb.BinFile | None] = {}

    def _get_eff_cached(fname: str) -> gb.BinFile | None:
        if fname not in eff_bin_cache:
            eff_bin_cache[fname] = _resolve_effective_strict(fname, context=f"校验 {fname} 引用完整性")
        return eff_bin_cache[fname]

    def _get_van_cached(fname: str) -> gb.BinFile | None:
        if fname not in van_bin_cache:
            van_bin_cache[fname] = _resolve_vanilla_strict(fname, context=f"读取原版 {fname}")
        return van_bin_cache[fname]

    def _validate_confirmed_table_refs(
        fname: str,
        table_name: str,
        fields: tuple[str, ...],
        *,
        valid_ids: set[str] | None,
        van_ids: set[str] | None,
        target_kind: str,
        sentinels: frozenset[str],
        target_label: str,
        ignore_self_key: bool = False,
    ) -> None:
        if valid_ids is None:
            return
        eff_bf = _get_eff_cached(fname)
        if eff_bf is None:
            return
        tbl = eff_bf.table(table_name)
        if tbl is None:
            return
        van_bf = _get_van_cached(fname)
        vtbl = van_bf.table(table_name) if van_bf is not None else None
        van_exact: collections.Counter[tuple[str, ...]] = collections.Counter()
        van_scope: collections.Counter[tuple[str, str, str]] = collections.Counter()
        if vtbl is not None:
            for _tn, _gn, _rk, _er, _o, vf, vtok, vscope, vak in _iter_table_row_ref_entries_structured(
                vtbl, fields, sentinels, ignore_self_key=ignore_self_key
            ):
                if van_ids is None or vtok not in van_ids:
                    van_exact[vak] += 1
                    van_scope[(vscope, vf, vtok)] += 1
        van_exact_scopes = {ak[1] for ak in van_exact if ak and ak[0] in ("key", "erow")}
        parsed_match = _find_rel_by_lower(parsed_map, f"gamedata/{fname}".lower())
        err_rel = parsed_match or f"GameData/{fname}"
        is_inherited = parsed_match is None
        for tn, gn, rkey, er_num, obj, fn, tok, scope, ak in _iter_table_row_ref_entries_structured(
            tbl, fields, sentinels, ignore_self_key=ignore_self_key
        ):
            if tok in valid_ids:
                continue
            if van_ids is None or tok not in van_ids:
                if ak[0] in ("key", "erow") and ak[1] in van_exact_scopes:
                    if van_exact[ak] > 0:
                        van_exact[ak] -= 1
                        continue
                elif van_scope[(scope, fn, tok)] > 0:
                    van_scope[(scope, fn, tok)] -= 1
                    continue
            was_in_van = bool(van_ids is not None and tok in van_ids)
            is_anon_or_group_key = (not rkey) or rkey == ">" or rkey == gn
            if is_anon_or_group_key and er_num > 0:
                diag_obj_key = f"shop_er:{er_num}" if tn == "店" else f"er:{er_num}"
                diag_row_id = diag_obj_key
            else:
                diag_obj_key = rkey or (f"er:{er_num}" if er_num > 0 else obj)
                diag_row_id = ""
            cids = c_index.find_bin_ref_conflicts(
                err_rel, tn, gn, rkey, er_num, fn,
                row_id=diag_row_id, target_kind=target_kind, raw_ref=tok,
            )
            hint_s = _hint_for_cids(cids) if cids else ""
            base_msg = f"{err_rel} [{obj}] 字段「{fn}」引用了不存在的{target_label}：{tok}"
            line = f"{base_msg}{hint_s}"
            errors.append(line)
            _emit_diag(
                category=(mmpf.CAT_DELETED_REF if was_in_van else mmpf.CAT_MISSING_REF),
                severity=mmpf.SEV_ERROR,
                rel_path=err_rel,
                table=tn,
                group=gn,
                object_key=diag_obj_key,
                object_display=obj,
                field=fn,
                raw_ref_value=tok,
                target_kind=target_kind,
                reason=base_msg,
                candidate_conflict_ids=cids,
                inherited_source=is_inherited,
                inherited_note=(f"引用来自未在本批修改的原版继承文件 {err_rel}。" if is_inherited else ""),
                suggestion=_sugg_for_cids(cids, inherited=is_inherited, target_kind=target_kind),
                export_line=line,
            )

    for ref_fnames, tbl_name, ref_flds, target_kind, ign_self in _CONFIRMED_REF_SPECS:
        if "Job.bin" in ref_fnames:
            continue
        valid_ids, van_ids, del_set, sentinels, tgt_label = _catalog_by_kind[target_kind]
        if valid_ids is None:
            continue
        abandoned_set = (abandoned.get(target_kind, set()) - valid_ids)
        need_reverse = bool(del_set) or bool(abandoned_set)
        for fn in ref_fnames:
            fn_low = f"gamedata/{fn}".lower()
            if fn_low in touched_lower or need_reverse:
                _validate_confirmed_table_refs(
                    fn,
                    tbl_name,
                    ref_flds,
                    valid_ids=valid_ids,
                    van_ids=van_ids,
                    target_kind=target_kind,
                    sentinels=sentinels,
                    target_label=tgt_label,
                    ignore_self_key=ign_self,
                )

    # 9. Dispos/*.bin (and GameData/Dispos/sub/*.bin generic ref check) newly-introduced missing refs
    def _emit_dispos_ref_err(
        rel_path: str,
        grp_name: str,
        er_num: int,
        obj: str,
        field_name: str,
        tgt_kind: str,
        tgt_label: str,
        tok: str,
        *,
        is_ai: bool,
        is_deleted: bool,
        inherited: bool,
        ai_behavior: str = "",
        ai_slot: int = 0,
    ) -> None:
        is_direct = mmd.is_dispos_rel_path(rel_path)
        if is_direct:
            cids = c_index.find_dispos_conflicts(
                rel_path, grp_name, er_num, field_name, target_kind=tgt_kind, raw_ref=tok
            )
        else:
            cids = c_index.find_bin_ref_conflicts(
                rel_path, "配置", grp_name, "", er_num, field_name, target_kind=tgt_kind, raw_ref=tok
            )
        hint_s = _hint_for_cids(cids) if cids else ""
        verb = "已删除" if is_deleted else "不存在"
        base_msg = f"{rel_path} [{obj}] 字段「{field_name}」引用了{verb}的{tgt_label}：{tok}"
        line = f"{base_msg}{hint_s}"
        errors.append(line)
        extra_note = ""
        if inherited:
            extra_note = f"引用来自未在本批修改的原版继承文件 {rel_path}。"
        if is_ai and ai_behavior:
            ai_note = f"（AI 行为 {ai_behavior} 参数槽 #{ai_slot}）"
            extra_note = f"{extra_note} {ai_note}".strip()
        _emit_diag(
            category=(mmpf.CAT_DISPOS_AI_REF if is_ai else (mmpf.CAT_DELETED_REF if is_deleted else mmpf.CAT_DISPOS_REF)),
            severity=mmpf.SEV_ERROR,
            rel_path=rel_path,
            table="配置",
            group=grp_name,
            object_key=(f"er:{er_num}" if er_num > 0 else obj),
            object_display=obj,
            field=field_name,
            raw_ref_value=tok,
            target_kind=tgt_kind,
            reason=f"{base_msg}{' ' + ai_note if (is_ai and ai_behavior) else ''}",
            candidate_conflict_ids=cids,
            inherited_source=inherited,
            inherited_note=extra_note,
            suggestion=_sugg_for_cids(cids, inherited=inherited, target_kind=tgt_kind),
            export_line=line,
        )

    if (
        final_pids is not None
        or final_iids is not None
        or final_rids is not None
        or final_legion_ids is not None
        or final_sids is not None
    ):
        for rel_path, bf in sorted(parsed_map.items()):
            if not _is_dispos_bin(rel_path):
                continue
            dt = bf.table("配置")
            if dt is None:
                continue
            van_bf = view.resolve_vanilla_bin(rel_path[len("GameData/"):])
            vdt = van_bf.table("配置") if van_bf is not None else None
            van_gmap = {g.name: g for g in vdt.groups} if vdt is not None else {}
            for grp in dt.groups:
                vgrp = van_gmap.get(grp.name)
                vgrp_rows = vgrp.rows if vgrp is not None else []
                v_erows = [int(getattr(vr, "excel_row", 0) or 0) for vr in vgrp_rows]
                g_erows = [int(getattr(gr, "excel_row", 0) or 0) for gr in grp.rows]
                use_erow_identity = (
                    bool(v_erows) and all(e > 0 for e in v_erows) and len(set(v_erows)) == len(v_erows)
                    and bool(g_erows) and all(e > 0 for e in g_erows) and len(set(g_erows)) == len(g_erows)
                )
                vrow_by_erow: dict[int, gb.Row] | None = (
                    {int(vr.excel_row): vr for vr in vgrp_rows} if use_erow_identity else None
                )
                for idx, row in enumerate(grp.rows):
                    vrow = vrow_by_erow.get(int(row.excel_row)) if vrow_by_erow is not None else None
                    er_num = int(getattr(row, "excel_row", 0) or 0)
                    obj = f"配置/{grp.name}[行{er_num}]" if er_num > 0 else f"配置/{grp.name}[#{idx}]"
                    if final_pids is not None:
                        cur_pid = str(row.values.get("個人", "") or "")
                        van_pid = str(vrow.values.get("個人", "") or "") if vrow is not None else ""
                        if cur_pid and cur_pid not in _PERSON_SENTINELS and cur_pid not in final_pids:
                            if not (vrow is not None and cur_pid == van_pid and (van_pids is None or cur_pid not in van_pids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "個人", "PID", "角色 PID", cur_pid, is_ai=False, is_deleted=False, inherited=False)
                    if final_iids is not None:
                        for ik, _dk in mc.ITEM_SLOTS:
                            cur_it = str(row.values.get(ik, "") or "")
                            van_it = str(vrow.values.get(ik, "") or "") if vrow is not None else ""
                            if cur_it and cur_it not in mgs._ITEM_SENTINELS and cur_it not in final_iids:
                                if not (vrow is not None and cur_it == van_it and (van_iids is None or cur_it not in van_iids)):
                                    _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, ik, "IID", "道具 IID", cur_it, is_ai=False, is_deleted=False, inherited=False)
                    if final_rids is not None:
                        cur_rid = str(row.values.get("乗り物", "") or "")
                        van_rid = str(vrow.values.get("乗り物", "") or "") if vrow is not None else ""
                        if cur_rid and cur_rid not in mgs._RIDE_SENTINELS and cur_rid not in final_rids:
                            if not (vrow is not None and cur_rid == van_rid and (van_rids is None or cur_rid not in van_rids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "乗り物", "RID", "坐骑 RID", cur_rid, is_ai=False, is_deleted=False, inherited=False)
                    if final_legion_ids is not None:
                        cur_lid = str(row.values.get("軍団兵", "") or "")
                        van_lid = str(vrow.values.get("軍団兵", "") or "") if vrow is not None else ""
                        if cur_lid and cur_lid not in mgs._LEGION_SENTINELS and cur_lid not in final_legion_ids:
                            if not (vrow is not None and cur_lid == van_lid and (van_legion_ids is None or cur_lid not in van_legion_ids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "軍団兵", "LID", "军团兵 LID", cur_lid, is_ai=False, is_deleted=False, inherited=False)
                    vrow_ai_allow: collections.Counter[tuple[str, str, str, int, str, str]] = collections.Counter()
                    if vrow is not None:
                        for v_actf, v_actn, v_af, v_si, v_tk, v_tok in _iter_dispos_ai_arg_refs_detailed(vrow):
                            v_cat = _catalog_by_kind[v_tk][1]
                            if v_cat is None or v_tok not in v_cat:
                                vrow_ai_allow[(v_actf, v_actn, v_af, v_si, v_tk, v_tok)] += 1
                    for act_f, act_n, arg_f, slot_i, tk, tok in _iter_dispos_ai_arg_refs_detailed(row):
                        valid_ids, van_ids, _del, _sent, tgt_label = _catalog_by_kind[tk]
                        if valid_ids is None or tok in valid_ids:
                            continue
                        if van_ids is None or tok not in van_ids:
                            allow_key = (act_f, act_n, arg_f, slot_i, tk, tok)
                            if vrow_ai_allow[allow_key] > 0:
                                vrow_ai_allow[allow_key] -= 1
                                continue
                        _emit_dispos_ref_err(
                            rel_path, grp.name, er_num, obj, arg_f, tk, tgt_label, tok,
                            is_ai=True, is_deleted=False, inherited=False,
                            ai_behavior=act_n, ai_slot=slot_i,
                        )

        # 9b. When vanilla PIDs / IIDs / RIDs / LIDs / SIDs were deleted, strictly verify ALL unmodified vanilla Dispos/*.bin
        if deleted_pids or deleted_iids or deleted_rids or deleted_lids or deleted_sids:
            parsed_lower = {k.lower() for k in parsed_map}
            seen_d_scan_err: set[str] = set()
            for scan_err in list(plan.vanilla_dispos_scan_errors) + view._van_index.dispos_scan_issues():
                if scan_err not in seen_d_scan_err:
                    seen_d_scan_err.add(scan_err)
                    line = f"核验已删除定义的出击配置反向引用失败：{scan_err}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Dispos",
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )

            live_dispos = dict(view._van_index.iter_matching(_is_dispos_bin))
            all_dispos_rels = sorted(set(live_dispos) | set(plan.vanilla_dispos_rels))
            for rel_path in all_dispos_rels:
                if rel_path.lower() in parsed_lower:
                    continue
                dp = live_dispos.get(rel_path)
                if dp is None:
                    dp = find_vanilla_file(
                        plan.vanilla_root, plan.vanilla_gamedata, rel_path, van_index=view._van_index
                    )
                if dp is None or not dp.is_file():
                    line = f"{rel_path} 在核验已删除定义的反向引用时缺失或无法访问"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    vbf = gb.read_bin(dp)
                except Exception as exc:
                    line = f"{rel_path} 在核验已删除定义的反向引用时读取或解析失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_BIN_FORMAT,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                vdt = vbf.table("配置")
                if vdt is None:
                    continue
                for grp in vdt.groups:
                    for idx, row in enumerate(grp.rows):
                        er_num = int(getattr(row, "excel_row", 0) or 0)
                        obj = f"配置/{grp.name}[行{er_num}]" if er_num > 0 else f"配置/{grp.name}[#{idx}]"
                        if deleted_pids:
                            pid = str(row.values.get("個人", "") or "")
                            if pid in deleted_pids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "個人", "PID", "角色 PID", pid, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_iids:
                            for ik, _dk in mc.ITEM_SLOTS:
                                it = str(row.values.get(ik, "") or "")
                                if it in deleted_iids:
                                    _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, ik, "IID", "道具 IID", it, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_rids:
                            rid = str(row.values.get("乗り物", "") or "")
                            if rid in deleted_rids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "乗り物", "RID", "坐骑 RID", rid, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_lids:
                            lid = str(row.values.get("軍団兵", "") or "")
                            if lid in deleted_lids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "軍団兵", "LID", "军团兵 LID", lid, is_ai=False, is_deleted=True, inherited=True)
                        for act_f, act_n, arg_f, slot_i, tk, tok in _iter_dispos_ai_arg_refs_detailed(row):
                            if tk == "PID" and tok in deleted_pids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "PID", "角色 PID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)
                            elif tk == "IID" and tok in deleted_iids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "IID", "道具 IID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)
                            elif tk == "SID" and tok in deleted_sids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "SID", "特技 SID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)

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
                line = str(exc)
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path="GameData/Terrain.bin",
                    reason=line,
                    export_line=line,
                )
                van_tbin_bf = None
            else:
                if van_tbin_bf is not None:
                    vtbl = van_tbin_bf.table("地形属性")
                    van_tids = {r.key for r in vtbl.rows if r.key} if vtbl is not None else None
                    if vtbl is None:
                        line = "原版 Terrain.bin 缺少「地形属性」定义表，无法确认地形定义是否被删除"
                        errors.append(line)
                        _emit_diag(
                            category=mmpf.CAT_COMPANION_DEP,
                            severity=mmpf.SEV_ERROR,
                            rel_path="GameData/Terrain.bin",
                            table="地形属性",
                            reason=line,
                            export_line=line,
                        )
                elif tbin_plan is not None and tbin_plan.in_vanilla:
                    line = "原版 Terrain.bin 已缺失或无法访问，无法确认地形定义是否被删除"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Terrain.bin",
                        table="地形属性",
                        reason=line,
                        export_line=line,
                    )
            if final_tids is None and (tbin_plan is not None and tbin_plan.in_vanilla):
                line = "合并后的 Terrain.bin 缺少「地形属性」定义表，无法完成地形引用完整性校验"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path="GameData/Terrain.bin",
                    table="地形属性",
                    reason=line,
                    export_line=line,
                )
        else:
            van_tids = view.resolve_table_ids(("Terrain.bin",), "地形属性", vanilla_only=True)
        deleted_tids = (van_tids - final_tids) if (van_tids is not None and final_tids is not None) else set()

        def _record_deleted_tid_refs(
            rel_path: str,
            refs_struct: list[tuple[str, str, str, str, str]],
            *,
            inherited: bool,
        ) -> None:
            per_tid_first: dict[str, tuple[str, str, str, str]] = {}
            per_tid_cnt: dict[str, int] = {}
            per_tid_cids: dict[str, list[str]] = {}
            for scope_gk, row_id, layer, loc_str, tid in refs_struct:
                if tid in deleted_tids:
                    per_tid_first.setdefault(tid, (scope_gk, row_id, layer, loc_str))
                    per_tid_cnt[tid] = per_tid_cnt.get(tid, 0) + 1
                    cell_cids = c_index.find_terrain_conflicts(rel_path, scope_gk, row_id, layer, tid=tid)
                    if cell_cids:
                        bucket = per_tid_cids.setdefault(tid, [])
                        for cid in cell_cids:
                            if cid not in bucket:
                                bucket.append(cid)
            for tid in sorted(per_tid_first):
                cnt = per_tid_cnt[tid]
                scope_gk, row_id, layer, first_loc = per_tid_first[tid]
                if cnt == 1:
                    line = (
                        f"{rel_path} [{first_loc}] 引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )
                else:
                    line = (
                        f"{rel_path} [{first_loc}] 等共 {cnt} 处引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )
                errors.append(line)
                cids = tuple(per_tid_cids.get(tid, ()))
                _emit_diag(
                    category=mmpf.CAT_TERRAIN_DELETED_TID,
                    severity=mmpf.SEV_ERROR,
                    rel_path=rel_path,
                    table="地形",
                    group=scope_gk,
                    object_key=row_id,
                    object_display=first_loc,
                    field=layer,
                    field_display=mmt._LAYER_LABELS.get(layer, layer),
                    raw_ref_value=tid,
                    target_kind="TID",
                    reason=line,
                    candidate_conflict_ids=cids,
                    inherited_source=inherited,
                    inherited_note=(f"引用来自未在本批修改的原版地形文件 {rel_path}。" if inherited else ""),
                    suggestion=_sugg_for_cids(cids, inherited=inherited, target_kind="TID"),
                    export_line=line,
                )

        unk_export_entries: list[tuple[str, str, str]] = []
        unk_struct_locs: dict[tuple[str, str], list[tuple[str, str, str, str]]] = {}
        staged_terr_map = staged_terrains or {}
        for rel_path, (build_res, _vp) in sorted(staged_terr_map.items()):
            refs_s_cached: list[tuple[str, str, str, str, str]] | None = None
            if deleted_tids:
                refs_s_cached = _collect_terrain_tid_refs_structured(
                    build_res.expected_doc,
                    modified_out_of_view_slots=build_res.modified_out_of_view_slots,
                    include_all_out_of_view=build_res.is_new_file,
                )
                _record_deleted_tid_refs(rel_path, refs_s_cached, inherited=False)
            if final_tids is not None and build_res.introduced_tids:
                intro_set = {
                    (loc_s, tid) for loc_s, tid in build_res.introduced_tids
                    if tid and tid not in final_tids and tid not in deleted_tids
                }
                if intro_set:
                    if refs_s_cached is None:
                        refs_s_cached = _collect_terrain_tid_refs_structured(
                            build_res.expected_doc,
                            modified_out_of_view_slots=build_res.modified_out_of_view_slots,
                            include_all_out_of_view=build_res.is_new_file,
                        )
                    struct_by_loc_tid: dict[tuple[str, str], tuple[str, str, str, str]] = {}
                    for sgk, rid, lyr, ls, t_val in refs_s_cached:
                        struct_by_loc_tid.setdefault((ls, t_val), (sgk, rid, lyr, ls))
                    for loc_str, tid in build_res.introduced_tids:
                        if not tid or tid in final_tids or tid in deleted_tids:
                            continue
                        unk_export_entries.append((rel_path, loc_str, tid))
                        hit_s = struct_by_loc_tid.get((loc_str, tid))
                        if hit_s is not None:
                            unk_struct_locs.setdefault((rel_path, tid), []).append(hit_s)

        if unk_export_entries:
            agg_w, det_w, _by_f = _aggregate_unknown_tid_warnings(unk_export_entries, verb="使用了")
            warnings.extend(agg_w)
            if warning_details_out is not None:
                warning_details_out.extend(det_w)
            unk_keys_sorted = sorted({(rp, tid) for rp, _ls, tid in unk_export_entries})
            for (rel_w, tid_w), aw in zip(unk_keys_sorted, agg_w):
                locs_w = unk_struct_locs.get((rel_w, tid_w), ())
                w_cids_list: list[str] = []
                for sgk, rid, lyr, _ls in locs_w:
                    for cid in c_index.find_terrain_conflicts(rel_w, sgk, rid, lyr, tid=tid_w):
                        if cid not in w_cids_list:
                            w_cids_list.append(cid)
                first_sgk, first_rid, first_lyr, first_loc = locs_w[0] if locs_w else ("", "", "", "")
                _emit_diag(
                    category=mmpf.CAT_TERRAIN_UNKNOWN_TID,
                    severity=mmpf.SEV_WARNING,
                    rel_path=rel_w,
                    table="地形",
                    group=first_sgk,
                    object_key=first_rid,
                    object_display=first_loc,
                    field=first_lyr,
                    field_display=mmt._LAYER_LABELS.get(first_lyr, first_lyr) if first_lyr else "",
                    raw_ref_value=tid_w,
                    target_kind="TID",
                    reason=aw,
                    candidate_conflict_ids=tuple(w_cids_list),
                    suggestion="如为自定义地形请确认已在 Terrain.bin 收录；若非预期可检查对应 Mod 地形修改。",
                    export_line=aw,
                )

        # 10b. When vanilla TIDs were deleted from Terrain.bin, strictly verify all unchanged & inherited vanilla terrains
        if deleted_tids:
            staged_lower = {k.lower() for k in staged_terr_map}
            del_preview = ", ".join(sorted(deleted_tids)[:3])

            seen_scan_err: set[str] = set()
            for scan_err in list(plan.vanilla_terrain_scan_errors) + view._van_index.terrain_scan_issues():
                if scan_err not in seen_scan_err:
                    seen_scan_err.add(scan_err)
                    line = f"核验已删除地形定义（{del_preview}）的反向引用失败：{scan_err}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Terrains",
                        reason=line,
                        inherited_source=True,
                        export_line=line,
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
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时缺失或无法访问"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    raw_bytes = tp.read_bytes()
                except OSError as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时读取失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    vdoc = mmt.parse_terrain_strict(raw_bytes, rel_path=rel_path, side_label="原版地形")
                except mmt.TerrainBlockError as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时解析失败：{exc.reason}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                except Exception as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时校验失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                vrefs_s = _collect_terrain_tid_refs_structured(mmt._parsed_to_expected(vdoc))
                _record_deleted_tid_refs(rel_path, vrefs_s, inherited=True)

    # 11. Icon pack post-choice validation: Job `_Clr` layer integrity & final effective BIN reference integrity
    icon_targets: set[str] = set()
    if staged_icons:
        icon_targets.update(staged_icons.keys())
    if plan.icon_baseline_records:
        icon_targets.update(plan.icon_baseline_records.keys())

    if plan.icon_job_pairs and any(mmi.icon_pack_kind(r) == "job" for r in icon_targets):
        j_issues = mmi.evaluate_job_layer_integrity(plan.icon_job_pairs, ch_map)
        job_arc_rel = next((r for r in sorted(icon_targets) if mmi.icon_pack_kind(r) == "job"), mmi.ICON_JOB_ARC_REL)
        for ji in j_issues:
            valid_cids = tuple(cid for cid in ji.conflict_ids if cid in plan.conflicts)
            if ji.severity == "blocker":
                errors.append(ji.message)
                _emit_diag(
                    category=mmpf.CAT_ICON_JOB_LAYER,
                    severity=mmpf.SEV_ERROR,
                    rel_path=job_arc_rel,
                    table="图标",
                    group="Icon_Job",
                    object_key=ji.clr_name or ji.base_name,
                    object_display=f"{ji.base_name} / {ji.clr_name}",
                    field="texture",
                    raw_ref_value=ji.clr_name or ji.base_name,
                    reason=ji.message,
                    candidate_conflict_ids=valid_cids,
                    suggestion=_sugg_for_cids(valid_cids),
                    export_line=ji.message,
                )
            else:
                warnings.append(ji.message)
                if warning_details_out is not None:
                    warning_details_out.append(ji.message)
                _emit_diag(
                    category=mmpf.CAT_ICON_WARNING,
                    severity=mmpf.SEV_WARNING,
                    rel_path=job_arc_rel,
                    table="图标",
                    group="Icon_Job",
                    object_key=ji.clr_name or ji.base_name,
                    object_display=f"{ji.base_name} / {ji.clr_name}",
                    field="texture",
                    raw_ref_value=ji.clr_name or ji.base_name,
                    reason=ji.message,
                    candidate_conflict_ids=valid_cids,
                    suggestion="请在图标对比预览中确认合成效果。",
                    export_line=ji.message,
                )

    for irel in sorted(icon_targets):
        pkind = mmi.icon_pack_kind(irel)
        if not pkind:
            continue
        van_tex_names: frozenset[str] | None = None
        fin_tex_names: frozenset[str] | None = None
        if staged_icons and irel in staged_icons:
            i_res, vp = staged_icons[irel]
            fin_tex_names = frozenset(i_res.expected_arc.textures.keys())
            if vp is not None:
                try:
                    van_arc = mmi.parse_icon_arc_strict(
                        vp.read_bytes(), rel_path=irel, side_label="原版图标校验"
                    )
                    van_tex_names = frozenset(van_arc.bntx.texture_by_name.keys())
                except Exception as exc:
                    line = f"{irel} 原版基线图标包读取失败，无法完成引用核验：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=irel,
                        table="图标",
                        reason=line,
                        export_line=line,
                    )
                    continue
        else:
            rec = plan.icon_baseline_records.get(irel)
            if rec is None:
                continue
            if rec.tier == "error":
                line = rec.error or f"{irel} 图标基线来源异常"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=irel,
                    table="图标",
                    reason=line,
                    export_line=line,
                )
                continue
            if not rec.exists or rec.resolved_path is None:
                continue
            try:
                van_arc = mmi.parse_icon_arc_strict(
                    rec.resolved_path.read_bytes(), rel_path=irel, side_label="原版图标校验"
                )
                van_tex_names = frozenset(van_arc.bntx.texture_by_name.keys())
                fin_tex_names = van_tex_names
            except Exception as exc:
                line = f"{irel} 原版基线图标包读取失败，无法完成引用核验：{exc}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=irel,
                    table="图标",
                    reason=line,
                    export_line=line,
                )
                continue

        if fin_tex_names is None:
            continue

        def _icon_conflict_hint_exact(key_lbl: str, _irel: str = irel) -> str:
            if not key_lbl:
                return ""
            exact_cids = c_index.find_icon_texture_conflicts(_irel, (key_lbl,))
            return mmpf.format_icon_conflict_hint_exact(exact_cids, plan, ch_map)

        bin_pairs: list[tuple[str, str, bool, gb.BinFile | None, gb.BinFile | None]] = []
        for comp_rel, tbl_name, is_dlc in mmi.icon_companion_bins_for_rel(irel):
            gd_name = Path(comp_rel).name
            _vp_chk, dep_err = _resolve_icon_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, comp_rel
            )
            if dep_err is not None:
                errors.append(dep_err)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=comp_rel,
                    reason=dep_err,
                    export_line=dep_err,
                )
                continue
            van_bf = _resolve_vanilla_strict(gd_name, context=f"核验 {irel} 依赖表 {comp_rel}")
            fin_key = _find_rel_by_lower(parsed_map, comp_rel.lower())
            fin_bf = parsed_map.get(fin_key) if fin_key is not None else van_bf
            if van_bf is not None or fin_bf is not None:
                bin_pairs.append((comp_rel, tbl_name, is_dlc, van_bf, fin_bf))

        if bin_pairs:
            van_fb_map: dict[str, frozenset[str]] | None = None
            fin_fb_map: dict[str, frozenset[str]] | None = None
            fin_sys_err: str | None = None
            if pkind == "skill":
                van_sys_names, fin_sys_names, fin_sys_err = _resolve_system_icon_tex_names_best_effort(
                    plan, staged_bytes
                )
                if van_sys_names:
                    van_fb_map = {mmi.ICON_SYSTEM_ARC_REL: van_sys_names}
                if fin_sys_names:
                    fin_fb_map = {mmi.ICON_SYSTEM_ARC_REL: fin_sys_names}

            i_errs, i_warns, i_wdets = mmi.validate_icon_bin_references(
                pkind,
                irel,
                van_tex_names,
                fin_tex_names,
                bin_pairs,
                conflict_hint_fn=_icon_conflict_hint_exact,
                van_fallback_arc_textures=van_fb_map,
                final_fallback_arc_textures=fin_fb_map,
            )
            if fin_sys_err and i_errs:
                errors.append(fin_sys_err)
                if diagnostics_out is not None:
                    _emit_diag(
                        category=mmpf.CAT_ICON_EXPLICIT_REF,
                        severity=mmpf.SEV_ERROR,
                        rel_path=mmi.ICON_SYSTEM_ARC_REL,
                        table="图标",
                        reason=fin_sys_err,
                        suggestion="请检查最终覆盖的 Layout/Textures/Icon_System.arc.zst 是否损坏，或改选有效版本。",
                        export_line=fin_sys_err,
                    )
            errors.extend(i_errs)
            warnings.extend(i_warns)
            if warning_details_out is not None:
                warning_details_out.extend(i_wdets)
            if diagnostics_out is not None:
                for iw in i_warns:
                    _emit_diag(
                        category=mmpf.CAT_ICON_WARNING,
                        severity=mmpf.SEV_WARNING,
                        rel_path=irel,
                        table="图标",
                        reason=iw,
                        export_line=iw,
                    )
                if i_errs:
                    # Collect exact structured diagnostics directly via mod_merge_icon resolver APIs (no regex)
                    emitted_icon_struct = 0
                    van_res_s = (
                        mmi._IsolatedIconArcResolver(
                            irel, van_tex_names, fallback_arc_textures=van_fb_map
                        )
                        if van_tex_names is not None
                        else None
                    )
                    fin_res_s = mmi._IsolatedIconArcResolver(
                        irel, fin_tex_names, fallback_arc_textures=fin_fb_map
                    )
                    exp_field_name = "表示アイコン" if pkind == "skill" else "アイコン名"

                    def _resolve_one_icon(
                        res_s: mmi._IsolatedIconArcResolver,
                        rid_s: str,
                        vals_s: dict[str, Any],
                    ) -> tuple[str | None, str, str]:
                        if pkind == "item":
                            return res_s.resolve_item_icon_detail(
                                rid_s,
                                icon_name=str(vals_s.get("アイコン名") or ""),
                                kind=int(vals_s.get("種類", 15)),
                                use=int(vals_s.get("用途", 0)),
                                category=int(vals_s.get("カテゴリ", 0)),
                                rarity=int(vals_s.get("レア度", 0)),
                            )
                        if pkind == "skill":
                            return res_s.resolve_skill_icon_detail(
                                rid_s,
                                disp_icon=str(vals_s.get("表示アイコン") or ""),
                                state_icon=str(vals_s.get("状態アイコン") or ""),
                            )
                        return res_s.resolve_job_icon_detail(
                            rid_s,
                            icon_name=str(vals_s.get("アイコン名") or ""),
                            sex=int(vals_s.get("性別", 0)),
                            arc_rel=mmi.ICON_JOB_ARC_REL,
                        )
                    for src_bin, tbl_name, is_dlc, v_bf, f_bf in bin_pairs:
                        if v_bf is None and f_bf is None:
                            continue
                        if v_bf is not None:
                            vt_c = v_bf.table(tbl_name)
                            if vt_c is None:
                                dlc_tag = "[DLC]" if is_dlc else ""
                                msg_s = f"{src_bin}{dlc_tag} 原版依赖表已存在但缺少目标表「{tbl_name}」，无法完整校验图标引用"
                                emitted_icon_struct += 1
                                _emit_diag(
                                    category=mmpf.CAT_COMPANION_DEP,
                                    severity=mmpf.SEV_ERROR,
                                    rel_path=src_bin,
                                    table=tbl_name,
                                    reason=msg_s,
                                    export_line=msg_s,
                                )
                                continue
                            v_sch_errs = mmi.validate_icon_table_schema(pkind, vt_c, src_bin, is_dlc=is_dlc, stage_label="原版")
                            if v_sch_errs:
                                for se in v_sch_errs:
                                    emitted_icon_struct += 1
                                    _emit_diag(
                                        category=mmpf.CAT_COMPANION_DEP,
                                        severity=mmpf.SEV_ERROR,
                                        rel_path=src_bin,
                                        table=tbl_name,
                                        reason=se,
                                        export_line=se,
                                    )
                                continue
                        if f_bf is None:
                            dlc_tag = "[DLC]" if is_dlc else ""
                            msg_s = f"{src_bin}{dlc_tag} 原版依赖表存在但无法取得最终有效表，无法完整校验图标引用"
                            emitted_icon_struct += 1
                            _emit_diag(
                                category=mmpf.CAT_COMPANION_DEP,
                                severity=mmpf.SEV_ERROR,
                                rel_path=src_bin,
                                table=tbl_name,
                                reason=msg_s,
                                export_line=msg_s,
                            )
                            continue
                        ft_c = f_bf.table(tbl_name)
                        if ft_c is None:
                            dlc_tag = "[DLC]" if is_dlc else ""
                            msg_s = f"{src_bin}{dlc_tag} 最终依赖表已存在但缺少目标表「{tbl_name}」，无法完整校验图标引用"
                            emitted_icon_struct += 1
                            _emit_diag(
                                category=mmpf.CAT_COMPANION_DEP,
                                severity=mmpf.SEV_ERROR,
                                rel_path=src_bin,
                                table=tbl_name,
                                reason=msg_s,
                                export_line=msg_s,
                            )
                            continue
                        f_sch_errs = mmi.validate_icon_table_schema(pkind, ft_c, src_bin, is_dlc=is_dlc, stage_label="最终")
                        if f_sch_errs:
                            for se in f_sch_errs:
                                emitted_icon_struct += 1
                                _emit_diag(
                                    category=mmpf.CAT_COMPANION_DEP,
                                    severity=mmpf.SEV_ERROR,
                                    rel_path=src_bin,
                                    table=tbl_name,
                                    reason=se,
                                    export_line=se,
                                )
                            continue
                        v_rows_map = {str(vr.key): vr.values for vr in v_bf.table(tbl_name).rows if vr.key} if v_bf is not None else {}
                        is_inh = _find_rel_by_lower(parsed_map, src_bin.lower()) is None
                        for row in ft_c.rows:
                            rid = str(row.key or "")
                            if not rid:
                                continue
                            f_tex, f_mode, f_miss = _resolve_one_icon(fin_res_s, rid, row.values)
                            f_exp_tok = mmi._row_explicit_token(pkind, row.values)
                            vvals = v_rows_map.get(rid)
                            if vvals is not None:
                                v_exp_tok = mmi._row_explicit_token(pkind, vvals)
                                v_tex, v_mode, _vm = (
                                    _resolve_one_icon(van_res_s, rid, vvals)
                                    if van_res_s is not None
                                    else (None, "", "")
                                )
                            else:
                                v_tex, v_mode, v_exp_tok = None, "", ""
                            if f_mode in ("missing_explicit", "explicit_fallback"):
                                is_new_broken = (
                                    vvals is None
                                    or v_mode == "explicit"
                                    or f_exp_tok != v_exp_tok
                                )
                                if is_new_broken:
                                    exact_names = tuple(dict.fromkeys(x for x in (v_tex, f_miss, f_exp_tok) if x))
                                    cids = c_index.find_icon_ref_conflicts(
                                        src_bin, tbl_name, rid, int(getattr(row, "excel_row", 0) or 0), exp_field_name, irel, exact_names
                                    )
                                    key_lbl = v_tex or f_miss or f_exp_tok
                                    hint_i = _icon_conflict_hint_exact(key_lbl)
                                    dlc_tag = "[DLC]" if is_dlc else ""
                                    if vvals is None:
                                        rtag = "新增行"
                                    elif v_mode == "explicit":
                                        rtag = f"原版显式命中 {v_tex} 已失效"
                                    else:
                                        rtag = f"显式字段变更 ({v_exp_tok or '空'} → {f_exp_tok})"
                                    fb_note = f"（虽自动回退至 {f_tex}，仍不可掩盖显式引用缺失）" if f_mode == "explicit_fallback" else ""
                                    msg_i = (
                                        f"{src_bin}{dlc_tag} [{tbl_name}/{rid}] 悬空显式图标引用：{f_miss or f_exp_tok}"
                                        f"（{rtag}）{fb_note}{f'；{hint_i}' if hint_i else ''}"
                                    )
                                    emitted_icon_struct += 1
                                    _emit_diag(
                                        category=mmpf.CAT_ICON_EXPLICIT_REF,
                                        severity=mmpf.SEV_ERROR,
                                        rel_path=src_bin,
                                        table=tbl_name,
                                        object_key=rid,
                                        object_display=f"{tbl_name}/{rid}",
                                        field=exp_field_name,
                                        raw_ref_value=f_miss or f_exp_tok,
                                        target_kind="ICON",
                                        reason=msg_i,
                                        candidate_conflict_ids=cids,
                                        inherited_source=is_inh,
                                        inherited_note=(f"图标引用来自未在本批修改的原版表 {src_bin}。" if is_inh else ""),
                                        suggestion=_sugg_for_cids(cids, inherited=is_inh, target_kind="ICON"),
                                        export_line=msg_i,
                                    )
                    if emitted_icon_struct == 0:
                        for ie in i_errs:
                            _emit_diag(
                                category=mmpf.CAT_ICON_EXPLICIT_REF,
                                severity=mmpf.SEV_ERROR,
                                rel_path=irel,
                                table="图标",
                                reason=ie,
                                export_line=ie,
                            )

    if msbt_warnings:
        mw_msgs = [wmsg for _rp, wmsg in msbt_warnings]
        preview = "；".join(mw_msgs[:5])
        suffix = f"…等共 {len(mw_msgs)} 项" if len(mw_msgs) > 5 else ""
        warnings.append(
            f"新增 MSBT 辅助区段校验已降级告警并原样透传（{len(mw_msgs)} 项，不阻断导出）：{preview}{suffix}"
        )
        if warning_details_out is not None:
            warning_details_out.extend(mw_msgs)
        if diagnostics_out is not None:
            for rel_p, wmsg in msbt_warnings:
                _emit_diag(
                    category=mmpf.CAT_MSBT_WARNING,
                    severity=mmpf.SEV_WARNING,
                    rel_path=rel_p,
                    table="MSBT",
                    reason=wmsg,
                    suggestion="该新增 MSBT 文件已原样透传；如游戏内出现异常请检查其 ATR1/辅助区段。",
                    export_line=wmsg,
                )

    if errors and raise_on_error:
        raise MergeValidationError(mmpf.format_validation_error_summary(errors, limit=12))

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
            mt.verify_raw_bin_bytes(blob_opt)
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
        mt.verify_raw_bin_bytes(blob)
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
    van_index: _VanillaPathIndex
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
    if romfs_root is not None and not _same_optional_root(Path(romfs_root), plan.romfs_root):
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

    if verify_inputs_unchanged is _ORIG_VERIFY_INPUTS_UNCHANGED:
        records = _verify_inputs_unchanged_structured(plan)
    else:
        records = [
            mmpf.InputDriftRecord(source="unknown", rel_path="", change_kind="modified", message=str(m))
            for m in verify_inputs_unchanged(plan)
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
    if romfs_root is not None and not _same_optional_root(Path(romfs_root), plan.romfs_root):
        raise MergeStaleInputError(
            "导出参数指定的只读 RomFS 目录与分析阶段不一致，禁止静默切换来源，请重新点击「分析」后再导出。"
        )
    drifts = verify_inputs_unchanged(plan)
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
    van_index: _VanillaPathIndex,
    consumed_resource_cids: set[str],
) -> tuple[bytes | None, bool]:
    """Resolve one plain RomFS resource file against frozen digests, returning `(blob_or_none, omitted)`."""
    a_disk_p = _mod_disk_path(plan.mod_a_root, plan.mod_a_files, rel_posix)
    b_disk_p = _mod_disk_path(plan.mod_b_root, plan.mod_b_files, rel_posix)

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
    v_state, vp, v_err = _probe_vanilla_file_strict(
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

    van_index = _VanillaPathIndex(plan.vanilla_root, plan.vanilla_gamedata)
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
        vp_path = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, p_rel, van_index=van_index)
        vr_path = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, r_rel, van_index=van_index)
        if vp_path is None:
            raise MergeValidationError(f"原版基线缺少 {p_rel}，无法导出角色合并结果")
        van_p_bytes = vp_path.read_bytes()
        van_p_bf = gb.read_bin(van_p_bytes)
        staged_vanilla_bins[p_rel] = van_p_bf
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
        if van_r_bf is not None:
            staged_vanilla_bins[r_rel] = van_r_bf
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
            mt.verify_raw_bin_bytes(merged_p_bytes)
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
            mt.verify_raw_bin_bytes(merged_r_bytes)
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
            mt.verify_raw_bin_bytes(blob)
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

        vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_posix, van_index=van_index)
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
            mt.verify_raw_bin_bytes(fast_blob)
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
    val_warnings = validate_merged_outputs_standalone(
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
                mt.verify_raw_bin_bytes(disk_bytes)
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
                mt.verify_raw_bin_bytes(disk_b)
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
            vp = find_vanilla_file(plan.vanilla_root, plan.vanilla_gamedata, rel_p, van_index=van_index)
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
