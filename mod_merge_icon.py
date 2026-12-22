"""mod_merge_icon.py - Headless (no-Tk) per-texture three-way merge for Icon_Item/Skill/Job packs.

Handles strictly the three Switch/Switch2 icon archives under `Layout/Textures/`:
- `Layout/Textures/Icon_Item.arc.zst`
- `Layout/Textures/Icon_Skill.arc.zst`
- `Layout/Textures/Icon_Job.arc.zst`

Key guarantees:
- Zero Tkinter / GUI / editor-session dependencies.
- Reuses `mod_merge_face` container parsing, lossless BNTX/SARC/Zstd rebuild, semantic comparison,
  independent disk readback verification, and on-demand single-texture decoding.
- Distinct conflict ID domain (`"Icon"`) and status codes (`icon_*`), never disguised as Face/FID.
- Job icon base sprite and `*_Clr` tint layer merge independently; preserves legal vanilla
  standalone sprites and pure new standalone base sprites; detects cross-source mixing,
  new orphan `*_Clr` layers, deleted paired `*_Clr` layers, and dimension mismatches.
- Reuses `game_assets.GameAssetResolver`'s exact `resolve_item_icon_detail`,
  `resolve_skill_icon_detail`, and `resolve_job_icon_detail` rules over an isolated single-pack
  texture set (zero vanilla / cross-pack / bundled PNG fallback).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Callable

import game_assets as ga
import gamedata_bin as gb
import mod_merge_face as mmf

CHOICE_A = mmf.CHOICE_A
CHOICE_B = mmf.CHOICE_B
CHOICE_BASE = mmf.CHOICE_BASE
VALID_CHOICES = mmf.VALID_CHOICES
TARGET_BNTX_ENTRY = mmf.TARGET_BNTX_ENTRY

ICON_ITEM_ARC_REL = ga.ICON_ITEM_ARC_REL
ICON_SKILL_ARC_REL = ga.ICON_SKILL_ARC_REL
ICON_SYSTEM_ARC_REL = ga.ICON_SYSTEM_ARC_REL
ICON_JOB_ARC_REL = ga.ICON_JOB_ARC_REL

ICON_ARC_CANONICAL_NAMES: dict[str, str] = {
    "icon_item.arc.zst": "Icon_Item.arc.zst",
    "icon_skill.arc.zst": "Icon_Skill.arc.zst",
    "icon_job.arc.zst": "Icon_Job.arc.zst",
}

ICON_ARC_CANONICAL_RELS: tuple[str, ...] = (
    ICON_ITEM_ARC_REL,
    ICON_SKILL_ARC_REL,
    ICON_JOB_ARC_REL,
)

ICON_PACK_KIND_BY_CANON: dict[str, str] = {
    ICON_ITEM_ARC_REL: "item",
    ICON_SKILL_ARC_REL: "skill",
    ICON_JOB_ARC_REL: "job",
}

ICON_KIND_LABEL_ZH: dict[str, str] = {
    "item": "道具图标",
    "skill": "技能图标",
    "job": "兵种图标",
}

ICON_KIND_TO_ARC_REL: dict[str, str] = {
    "item": ICON_ITEM_ARC_REL,
    "skill": ICON_SKILL_ARC_REL,
    "job": ICON_JOB_ARC_REL,
}

# Companion BIN dependencies (base first, then DLC tables)
ICON_BIN_SPECS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "item": (
        ("GameData/Item.bin", "アイテム", False),
        ("GameData/Item_P0.bin", "アイテム", True),
        ("GameData/Item_P1.bin", "アイテム", True),
    ),
    "skill": (
        ("GameData/Skill.bin", "スキル", False),
        ("GameData/Skill_P0.bin", "スキル", True),
        ("GameData/Skill_P1.bin", "スキル", True),
    ),
    "job": (
        ("GameData/Job.bin", "兵種", False),
    ),
}

ALL_ICON_COMPANION_BINS_LOW: frozenset[str] = frozenset(
    rel.lower() for specs in ICON_BIN_SPECS.values() for rel, _tbl, _dlc in specs
)

# Required icon lookup fields & schema categories per pack kind (base + DLC)
REQUIRED_ICON_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "item": (
        ("アイコン名", "string"),
        ("種類", "int"),
        ("用途", "int"),
        ("カテゴリ", "int"),
        ("レア度", "int"),
    ),
    "skill": (
        ("表示アイコン", "string"),
        ("状態アイコン", "string"),
    ),
    "job": (
        ("アイコン名", "string"),
        ("性別", "int"),
    ),
}

_INT_FTYPES = frozenset({"u8", "s8", "u16", "s16", "u32", "s32", "u64", "s64"})


def validate_icon_table_schema(
    pack_kind: str,
    tbl: Any,
    src_bin: str,
    *,
    is_dlc: bool = False,
    stage_label: str = "",
) -> list[str]:
    """Validate that required icon lookup fields exist with expected types on `tbl`."""
    reqs = REQUIRED_ICON_FIELDS.get(pack_kind, ())
    if not reqs:
        return []
    dlc_tag = "[DLC]" if is_dlc else ""
    stage_txt = f"{stage_label}" if stage_label else ""
    tname = str(getattr(tbl, "name", "") or "")
    fields_by_name: dict[str, Any] = {
        str(getattr(f, "name", "")): f for f in (getattr(tbl, "fields", None) or ())
    }
    errs: list[str] = []
    for fname, expected_kind in reqs:
        fdef = fields_by_name.get(fname)
        if fdef is None:
            errs.append(
                f"{src_bin}{dlc_tag} {stage_txt}目标表「{tname}」缺少必要图标字段「{fname}」，无法完整校验图标引用"
            )
            continue
        ftype = str(getattr(fdef, "ftype", "") or "").lower()
        if expected_kind == "string" and ftype != "string":
            errs.append(
                f"{src_bin}{dlc_tag} {stage_txt}目标表「{tname}」字段「{fname}」类型非法（预期 string，实际 {ftype or '未知'}）"
            )
        elif expected_kind == "int" and ftype not in _INT_FTYPES:
            errs.append(
                f"{src_bin}{dlc_tag} {stage_txt}目标表「{tname}」字段「{fname}」类型非法（预期整数，实际 {ftype or '未知'}）"
            )
    if errs:
        return errs
    # Also verify runtime value types on every row (avoid treating bad types as empty defaults)
    for row in getattr(tbl, "rows", None) or ():
        rid = str(getattr(row, "key", "") or "<无键>")
        vals = getattr(row, "values", None) or {}
        for fname, expected_kind in reqs:
            if fname not in vals:
                errs.append(
                    f"{src_bin}{dlc_tag} {stage_txt}[{tname}/{rid}] 缺少必要图标字段值「{fname}」"
                )
                return errs
            v = vals[fname]
            if expected_kind == "string":
                if not isinstance(v, str):
                    errs.append(
                        f"{src_bin}{dlc_tag} {stage_txt}[{tname}/{rid}] 字段「{fname}」值类型非法（预期 str，实际 {type(v).__name__}）"
                    )
                    return errs
            else:
                if isinstance(v, bool) or not isinstance(v, int):
                    errs.append(
                        f"{src_bin}{dlc_tag} {stage_txt}[{tname}/{rid}] 字段「{fname}」值类型非法（预期 int，实际 {type(v).__name__}）"
                    )
                    return errs
    return errs


def _job_variant_tag(tex_name: str) -> str:
    if not tex_name:
        return "无"
    if tex_name.endswith("下馬"):
        return "下馬"
    if tex_name.endswith("男"):
        return "男"
    if tex_name.endswith("女"):
        return "女"
    if tex_name.endswith("小"):
        return "小"
    return "无后缀"


def _describe_job_variant_shift(old_tex: str, new_tex: str) -> str:
    ot = _job_variant_tag(old_tex)
    nt = _job_variant_tag(new_tex)
    if ot != nt:
        return f"变体 {ot}→{nt}"
    return "命中贴图变体变化"

# Distinct UI / table status markers (GOAL Section 2)
ICON_INHERIT_VANILLA_DISPLAY = "（该侧未提供包，沿用原版）"
ICON_ABSENT_VANILLA_DISPLAY = "（原版不存在）"
ICON_ABSENT_SIDE_DISPLAY = "（不存在）"
ICON_DELETED_DISPLAY = "（已删除）"
ICON_DROP_ADDED_DISPLAY = "（不保留新增）"
ICON_UNDECODABLE_DISPLAY = "（无法解码）"
ICON_MISSING_LAYER_DISPLAY = "（缺层）"
ICON_PENDING_LAYER_DISPLAY = "（关联层待选）"

# Re-exported exceptions & core types for convenience
IconBlockError = mmf.FaceBlockError
IconUnresolvedConflictError = mmf.FaceUnresolvedConflictError
IconReadbackError = mmf.FaceReadbackError
IconTextureSummary = mmf.FaceTextureSummary
IconBuildResult = mmf.FaceBuildResult
DecodedIconPreview = mmf.DecodedFacePreview


# ---------------------------------------------------------------------------
# Path, Pack Kind & Conflict ID Helpers
# ---------------------------------------------------------------------------

def is_icon_arc_rel_path(rel_posix: str) -> bool:
    """Return True strictly for `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst` (case-insensitive)."""
    parts = Path(rel_posix).parts
    return (
        len(parts) == 3
        and parts[0].lower() == "layout"
        and parts[1].lower() == "textures"
        and parts[2].lower() in ICON_ARC_CANONICAL_NAMES
    )


def canonical_icon_arc_rel(rel_posix: str) -> str:
    """Normalize a matching icon archive path to `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst`."""
    parts = Path(rel_posix).parts
    if len(parts) == 3 and parts[0].lower() == "layout" and parts[1].lower() == "textures":
        cname = ICON_ARC_CANONICAL_NAMES.get(parts[2].lower())
        if cname is not None:
            return f"Layout/Textures/{cname}"
    return rel_posix


def icon_pack_stem(rel_posix: str) -> str:
    """Return pack stem: `Icon_Item`, `Icon_Skill`, or `Icon_Job`."""
    name = Path(canonical_icon_arc_rel(rel_posix)).name
    if name.endswith(".arc.zst"):
        return name[: -len(".arc.zst")]
    return Path(name).stem


def icon_pack_kind(rel_posix: str) -> str:
    """Return `'item'`, `'skill'`, `'job'`, or `''` for non-whitelist paths."""
    return ICON_PACK_KIND_BY_CANON.get(canonical_icon_arc_rel(rel_posix), "")


def icon_pack_label(rel_posix: str) -> str:
    """Return Chinese label for the icon pack (`道具图标` / `技能图标` / `兵种图标`)."""
    return ICON_KIND_LABEL_ZH.get(icon_pack_kind(rel_posix), "图标")


def icon_companion_bins_for_rel(rel_posix: str) -> tuple[tuple[str, str, bool], ...]:
    """Return `(rel_path, table_name, is_dlc)` tuples for the given icon pack."""
    return ICON_BIN_SPECS.get(icon_pack_kind(rel_posix), ())


def make_icon_conflict_id(
    rel_path: str,
    sarc_entry: str,
    raw_texture_name: str,
) -> str:
    """Canonical conflict ID matching `mod_merge.make_conflict_id(rel_path, 'Icon', sarc_entry, raw_name, 'texture')`."""
    return json.dumps(
        [rel_path, "Icon", sarc_entry, raw_texture_name, "texture"],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def can_decode_icon_textures() -> bool:
    return mmf.can_decode_face_textures()


def missing_icon_decode_deps() -> list[str]:
    return mmf.missing_face_decode_deps()


# ---------------------------------------------------------------------------
# Job `_Clr` Layer Helpers
# ---------------------------------------------------------------------------

def is_job_clr_texture_name(texture_name: str) -> bool:
    """Return True for exact trailing `_Clr` tint mask texture names (`len > 4`)."""
    return bool(texture_name) and texture_name.endswith("_Clr") and len(texture_name) > 4


def job_pair_base_name(texture_name: str) -> str:
    if is_job_clr_texture_name(texture_name):
        return texture_name[:-4]
    return texture_name


def job_pair_partner_name(texture_name: str) -> str:
    if is_job_clr_texture_name(texture_name):
        return texture_name[:-4]
    return f"{texture_name}_Clr"


def job_layer_role(texture_name: str, partner_exists: bool | None = None) -> str:
    """Return `'clr'`, `'base'`, or `'standalone'`."""
    if is_job_clr_texture_name(texture_name):
        return "clr"
    if partner_exists is False:
        return "standalone"
    return "base"


def job_layer_role_label(role: str) -> str:
    if role == "clr":
        return "着色层(_Clr)"
    if role == "standalone":
        return "独立主图"
    return "主图"


def composite_job_icon_preview(
    base_img: Any,
    clr_img: Any | None,
    tint_rgb: tuple[int, int, int] = (82, 160, 255),
) -> Any:
    """Composite a job sprite with its `*_Clr` layer using `GameAssetResolver._composite_job_clr_layer`."""
    if clr_img is None:
        return base_img.copy() if hasattr(base_img, "copy") else base_img
    return ga.GameAssetResolver._composite_job_clr_layer(base_img, clr_img, tint_rgb)


# ---------------------------------------------------------------------------
# Data Models (lightweight, zero pixel blobs)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class IconRefTarget:
    """One BIN row associated with a texture in an icon pack."""

    source_bin: str  # e.g. "GameData/Item.bin"
    table_name: str  # "アイテム" | "スキル" | "兵種"
    row_id: str      # raw IID_/SID_/JID_
    row_name_zh: str = ""
    match_mode: str = ""  # "explicit" | "auto" | "explicit_fallback" | "missing_explicit"
    explicit_token: str = ""
    is_dlc: bool = False
    variant_note: str = ""  # e.g. "下馬" / "性別=女"
    # Per-side provenance: tuple of (side_label, match_mode_label, explicit_token, variant_note)
    side_details: tuple[tuple[str, str, str, str], ...] = ()

    @property
    def unique_key(self) -> tuple[str, str, str]:
        return (self.source_bin.lower(), self.table_name, self.row_id)

    @property
    def match_mode_label(self) -> str:
        if self.match_mode == "explicit":
            return "显式引用"
        if self.match_mode == "auto":
            return "推断匹配"
        if self.match_mode == "explicit_fallback":
            return "显式缺失→推断回退"
        if self.match_mode == "missing_explicit":
            return "显式缺失"
        return "未命中"


@dataclass(frozen=True)
class IconJobLayerSnapshot:
    """Lightweight per-pair snapshot for `Icon_Job.arc.zst` (no pixel bytes retained)."""

    base_name: str
    clr_name: str
    base_vanilla: IconTextureSummary | None = None
    base_a: IconTextureSummary | None = None
    base_b: IconTextureSummary | None = None
    clr_vanilla: IconTextureSummary | None = None
    clr_a: IconTextureSummary | None = None
    clr_b: IconTextureSummary | None = None
    # "fixed_van" | "fixed_a" | "fixed_b" | "fixed_same" | "fixed_del" | "conflict"
    base_decision_kind: str = ""
    clr_decision_kind: str = ""
    base_conflict_id: str | None = None
    clr_conflict_id: str | None = None
    vanilla_had_base: bool = False
    vanilla_had_clr: bool = False


@dataclass(frozen=True)
class IconJobLayerIssue:
    """Issue detected for a job base + `_Clr` pair (blocker or warning)."""

    severity: str  # "blocker" | "warning"
    issue_kind: str  # "orphan_clr_new" | "dim_mismatch" | "clr_deleted" | "cross_source_mix"
    base_name: str
    clr_name: str
    message: str
    resolvable_by_choice: bool = False
    conflict_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class IconAnalysisResult:
    """Result of analyzing one `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst` archive."""

    rel_path: str
    pack_kind: str  # "item" | "skill" | "job"
    in_vanilla: bool
    in_a: bool
    in_b: bool
    unchanged: bool
    strategy: str
    records: list[mmf.FaceEntryRecord]
    notes: list[str]
    vanilla_tex_count: int
    a_tex_count: int
    b_tex_count: int
    vanilla_tex_names: frozenset[str] = field(default_factory=frozenset)
    a_tex_names: frozenset[str] = field(default_factory=frozenset)
    b_tex_names: frozenset[str] = field(default_factory=frozenset)
    job_pairs: dict[str, IconJobLayerSnapshot] = field(default_factory=dict)
    job_issues: tuple[IconJobLayerIssue, ...] = ()
    job_pair_count_vanilla: int = 0
    job_standalone_count_vanilla: int = 0


# ---------------------------------------------------------------------------
# Isolated Single-Pack GameAssetResolver (ZERO vanilla / cross-pack / PNG fallback)
# ---------------------------------------------------------------------------

class _IsolatedIconArcResolver(ga.GameAssetResolver):
    """Executes `GameAssetResolver.resolve_*_icon_detail` over ONE explicit texture name set.

    Never reads disk, never falls back to vanilla, another pack, or bundled `icons/jobs/*.png`.
    """

    def __init__(
        self,
        target_arc_rel: str,
        texture_names: frozenset[str] | set[str],
        *,
        fallback_arc_textures: dict[str, frozenset[str] | set[str]] | None = None,
    ) -> None:
        super().__init__(vanilla_root=None, mod_root=None, romfs_root=None)
        self._target_arc_rel = canonical_icon_arc_rel(target_arc_rel)
        self._target_arc_low = self._target_arc_rel.lower()
        self._isolated_map: dict[str, None] = {str(n): None for n in texture_names}
        self._fallback_maps: dict[str, dict[str, None]] = {
            str(k).lower(): {str(n): None for n in v}
            for k, v in (fallback_arc_textures or {}).items()
            if v
        }
        self._pack_kind = icon_pack_kind(self._target_arc_rel)

    def _load_arc_layers(self, rel_path: str) -> list[tuple[str, str, dict[str, Any]]]:
        rel_low = str(rel_path or "").lower()
        if rel_low == self._target_arc_low:
            if not self._isolated_map:
                # Preserve non-empty layer list marker vs missing archive distinction:
                # an existing empty archive MUST report missing_explicit rather than ""!
                return [("isolated", "effective", self._isolated_map)]
            return [("isolated", "effective", self._isolated_map)]
        fb_map = self._fallback_maps.get(rel_low)
        if fb_map:
            return [("isolated_fallback", "fallback", fb_map)]
        return []

    def detect_job_icon_arc(self) -> str:
        return ICON_JOB_ARC_REL if self._pack_kind == "job" else ""

    def _find_bundled_job_icon_png(self, jid: str, icon_name: str = "") -> tuple[Path | None, str, str]:
        return None, "", ""


def resolve_icon_for_row(
    pack_kind: str,
    texture_names: frozenset[str] | set[str],
    row_id: str,
    values: dict[str, Any],
    *,
    arc_rel: str = "",
) -> tuple[str | None, str, str]:
    """Resolve one BIN row strictly against `texture_names` using `game_assets.py`'s exact rules."""
    target_rel = arc_rel or ICON_KIND_TO_ARC_REL.get(pack_kind, "")
    resolver = _IsolatedIconArcResolver(target_rel, texture_names)
    if pack_kind == "item":
        icon_name = str(values.get("アイコン名") or "")
        return resolver.resolve_item_icon_detail(
            row_id,
            icon_name=icon_name,
            kind=int(values.get("種類", 15)),
            use=int(values.get("用途", 0)),
            category=int(values.get("カテゴリ", 0)),
            rarity=int(values.get("レア度", 0)),
        )
    if pack_kind == "skill":
        disp_icon = str(values.get("表示アイコン") or "")
        state_icon = str(values.get("状態アイコン") or "")
        return resolver.resolve_skill_icon_detail(
            row_id,
            disp_icon=disp_icon,
            state_icon=state_icon,
        )
    if pack_kind == "job":
        icon_name = str(values.get("アイコン名") or "")
        return resolver.resolve_job_icon_detail(
            row_id,
            icon_name=icon_name,
            sex=int(values.get("性別", 0)),
            arc_rel=ICON_JOB_ARC_REL,
        )
    return None, "", ""


def _row_explicit_token(pack_kind: str, values: dict[str, Any]) -> str:
    if pack_kind == "item":
        return str(values.get("アイコン名") or "").strip()
    if pack_kind == "skill":
        return str(values.get("表示アイコン") or "").strip()
    if pack_kind == "job":
        return str(values.get("アイコン名") or "").strip()
    return ""


def _job_variant_note(row_id: str, values: dict[str, Any]) -> str:
    parts: list[str] = []
    sex = int(values.get("性別", 0))
    if sex == 1:
        parts.append("性別=男")
    elif sex == 2:
        parts.append("性別=女")
    if str(row_id or "").endswith("下馬") or str(values.get("アイコン名") or "").endswith("下馬"):
        parts.append("下馬")
    return " / ".join(parts)


def collect_icon_refs_from_bins(
    pack_kind: str,
    texture_names: frozenset[str] | set[str],
    bin_sources: list[tuple[str, str, bool, gb.BinFile]],
    *,
    zh_lookup: Callable[[str], str | None] | None = None,
) -> dict[str, list[IconRefTarget]]:
    """Map `texture_name -> [IconRefTarget, ...]` for all rows in `bin_sources`.

    Each `(source_bin, table_name, is_dlc, bin_file)` is resolved strictly against `texture_names`.
    """
    target_rel = ICON_KIND_TO_ARC_REL.get(pack_kind, "")
    resolver = _IsolatedIconArcResolver(target_rel, texture_names)
    by_tex: dict[str, list[IconRefTarget]] = {}
    for source_bin, table_name, is_dlc, bf in bin_sources:
        tbl = bf.table(table_name)
        if tbl is None:
            continue
        for row in tbl.rows:
            rid = str(row.key or "")
            if not rid:
                continue
            vals = row.values
            if pack_kind == "item":
                exp_tok = str(vals.get("アイコン名") or "").strip()
                tex, mode, _miss = resolver.resolve_item_icon_detail(
                    rid,
                    icon_name=exp_tok,
                    kind=int(vals.get("種類", 15)),
                    use=int(vals.get("用途", 0)),
                    category=int(vals.get("カテゴリ", 0)),
                    rarity=int(vals.get("レア度", 0)),
                )
                vnote = ""
            elif pack_kind == "skill":
                exp_tok = str(vals.get("表示アイコン") or "").strip()
                tex, mode, _miss = resolver.resolve_skill_icon_detail(
                    rid,
                    disp_icon=exp_tok,
                    state_icon=str(vals.get("状態アイコン") or ""),
                )
                vnote = ""
            elif pack_kind == "job":
                exp_tok = str(vals.get("アイコン名") or "").strip()
                tex, mode, _miss = resolver.resolve_job_icon_detail(
                    rid,
                    icon_name=exp_tok,
                    sex=int(vals.get("性別", 0)),
                    arc_rel=ICON_JOB_ARC_REL,
                )
                vnote = _job_variant_note(rid, vals)
            else:
                continue
            if not tex:
                continue
            zh = zh_lookup(rid) if zh_lookup is not None else None
            by_tex.setdefault(tex, []).append(
                IconRefTarget(
                    source_bin=source_bin,
                    table_name=table_name,
                    row_id=rid,
                    row_name_zh=str(zh or ""),
                    match_mode=mode,
                    explicit_token=exp_tok,
                    is_dlc=is_dlc,
                    variant_note=vnote,
                )
            )
    return by_tex


def merge_icon_refs_three_way(
    pack_kind: str,
    van_tex_names: frozenset[str] | set[str],
    a_tex_names: frozenset[str] | set[str],
    b_tex_names: frozenset[str] | set[str],
    side_bin_sources: list[tuple[str, str, str, bool, gb.BinFile]],
    *,
    zh_lookup: Callable[[str], str | None] | None = None,
) -> dict[str, list[IconRefTarget]]:
    """Collect and deduplicate associated BIN objects across vanilla/Mod A/Mod B.

    - Each side resolves strictly against THAT side's own effective texture set.
    - Deduplicates strictly by `(canonical_bin_rel.lower(), table_name, row_id)` so identical
      objects present in vanilla + A + B count as 1 unique object (never 3x).
    - Preserves per-side provenance and match basis in `side_details`.

    `side_bin_sources`: list of `(side_label, canonical_source_bin, table_name, is_dlc, bin_file)`.
    """
    side_tex_map = {
        "原版": van_tex_names,
        "Mod A": a_tex_names,
        "Mod B": b_tex_names,
    }
    # (tex_name, canonical_bin_low, table_name, row_id) -> aggregated fields
    agg: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for side_label, canon_bin, table_name, is_dlc, bf in side_bin_sources:
        tex_set = side_tex_map.get(side_label, frozenset())
        if not tex_set:
            continue
        side_map = collect_icon_refs_from_bins(
            pack_kind,
            tex_set,
            [(canon_bin, table_name, is_dlc, bf)],
            zh_lookup=zh_lookup,
        )
        for tex_name, rlist in side_map.items():
            for rf in rlist:
                key = (tex_name, canon_bin.lower(), table_name, rf.row_id)
                detail = (side_label, rf.match_mode_label, rf.explicit_token, rf.variant_note)
                entry = agg.get(key)
                if entry is None:
                    agg[key] = {
                        "source_bin": canon_bin,
                        "table_name": table_name,
                        "row_id": rf.row_id,
                        "row_name_zh": rf.row_name_zh,
                        "match_mode": rf.match_mode,
                        "explicit_token": rf.explicit_token,
                        "is_dlc": is_dlc,
                        "variant_note": rf.variant_note,
                        "side_details": [detail],
                    }
                else:
                    if not entry["row_name_zh"] and rf.row_name_zh:
                        entry["row_name_zh"] = rf.row_name_zh
                    if detail not in entry["side_details"]:
                        entry["side_details"].append(detail)
                    # Keep the most authoritative match_mode label if sides differ
                    if entry["match_mode"] != "explicit" and rf.match_mode == "explicit":
                        entry["match_mode"] = rf.match_mode
                        entry["explicit_token"] = rf.explicit_token
                    elif not entry["explicit_token"] and rf.explicit_token:
                        entry["explicit_token"] = rf.explicit_token

    out: dict[str, list[IconRefTarget]] = {}
    for (tex_name, _bin_low, _tbl, _rid), entry in agg.items():
        out.setdefault(tex_name, []).append(
            IconRefTarget(
                source_bin=entry["source_bin"],
                table_name=entry["table_name"],
                row_id=entry["row_id"],
                row_name_zh=entry["row_name_zh"],
                match_mode=entry["match_mode"],
                explicit_token=entry["explicit_token"],
                is_dlc=entry["is_dlc"],
                variant_note=entry["variant_note"],
                side_details=tuple(entry["side_details"]),
            )
        )
    return out


def build_tex_names_from_archive(zst_bytes: bytes, rel_path: str, side_label: str) -> frozenset[str]:
    """Strictly parse an icon archive and return its raw texture name set."""
    arc = mmf.parse_face_arc_strict(zst_bytes, rel_path=rel_path, side_label=side_label)
    return frozenset(arc.bntx.texture_by_name.keys())


# ---------------------------------------------------------------------------
# Public Core Entry Points (Reusing mod_merge_face)
# ---------------------------------------------------------------------------

def parse_icon_arc_strict(
    zst_bytes: bytes,
    *,
    rel_path: str,
    side_label: str,
    require_resdic_lookup: bool = False,
    require_canonical_rlt: bool = False,
) -> mmf.ParsedFaceArc:
    """Strictly validate Zstd, SARC, BNTX, _STR, BRTI, BRTD, _DIC, and _RLT."""
    return mmf.parse_face_arc_strict(
        zst_bytes,
        rel_path=rel_path,
        side_label=side_label,
        require_resdic_lookup=require_resdic_lookup,
        require_canonical_rlt=require_canonical_rlt,
    )


def _side_decision_kind(
    in_van: bool,
    in_a: bool,
    in_b: bool,
    dec: tuple[Any, ...] | None,
    vt: mmf.ParsedTexture | mmf._AbsentType,
    at: mmf.ParsedTexture | mmf._AbsentType,
    bt: mmf.ParsedTexture | mmf._AbsentType,
) -> tuple[str, str | None]:
    if dec is None:
        return "fixed_del", None
    if dec[0] == "conflict":
        return "conflict", str(dec[1])
    picked = dec[1]
    if picked is mmf._ABSENT:
        return "fixed_del", None
    a_eq_v = mmf.textures_semantically_equal(at, vt)
    b_eq_v = mmf.textures_semantically_equal(bt, vt)
    a_eq_b = mmf.textures_semantically_equal(at, bt)
    if in_van and a_eq_v and b_eq_v:
        return "fixed_van", None
    if a_eq_b:
        return "fixed_same", None
    if a_eq_v:
        return "fixed_b", None
    if b_eq_v:
        return "fixed_a", None
    return "fixed_van", None


def _build_summary_for_side(
    tname: str,
    side_present: bool,
    vt: mmf.ParsedTexture | mmf._AbsentType,
    st: mmf.ParsedTexture | mmf._AbsentType,
    *,
    is_base: bool,
) -> IconTextureSummary:
    if is_base:
        if isinstance(vt, mmf.ParsedTexture):
            return vt.to_summary(state="present")
        return IconTextureSummary(state="absent_vanilla", name=tname)
    if not side_present:
        if isinstance(vt, mmf.ParsedTexture):
            return vt.to_summary(state="inherited_vanilla")
        return IconTextureSummary(state="absent_side", name=tname)
    if isinstance(st, mmf.ParsedTexture):
        return st.to_summary(state="present")
    return IconTextureSummary(
        state="deleted" if isinstance(vt, mmf.ParsedTexture) else "absent_side",
        name=tname,
    )


def _extract_job_pairs_from_core(
    core: mmf._PlannedFaceCore,
) -> tuple[dict[str, IconJobLayerSnapshot], tuple[IconJobLayerIssue, ...], int, int]:
    """Build lightweight per-pair layer snapshots and initial layer issues for `Icon_Job.arc.zst`."""
    if core.strategy == "blocked":
        return {}, (), 0, 0

    in_van = core.van_arc is not None
    van_map = core.van_arc.bntx.texture_by_name if core.van_arc is not None else {}
    if in_van:
        eff_a_map = core.a_arc.bntx.texture_by_name if core.a_arc is not None else van_map
        eff_b_map = core.b_arc.bntx.texture_by_name if core.b_arc is not None else van_map
    else:
        eff_a_map = core.a_arc.bntx.texture_by_name if core.a_arc is not None else {}
        eff_b_map = core.b_arc.bntx.texture_by_name if core.b_arc is not None else {}

    van_clrs = {n for n in van_map if is_job_clr_texture_name(n)}
    van_pairs = {n[:-4] for n in van_clrs if n[:-4] in van_map}
    van_standalone = {n for n in van_map if not is_job_clr_texture_name(n) and f"{n}_Clr" not in van_map}

    all_names = set(van_map) | set(eff_a_map) | set(eff_b_map)
    all_bases = sorted({job_pair_base_name(n) for n in all_names})

    job_pairs: dict[str, IconJobLayerSnapshot] = {}
    for base_name in all_bases:
        clr_name = f"{base_name}_Clr"
        has_any_clr = (clr_name in all_names)
        b_dec = core.tex_decisions.get(base_name)
        c_dec = core.tex_decisions.get(clr_name)
        # Only track pairs that actually involve a change on either layer OR have a _Clr layer
        b_changed = b_dec is not None and (
            b_dec[0] == "conflict"
            or not mmf.textures_semantically_equal(
                eff_a_map.get(base_name, mmf._ABSENT), van_map.get(base_name, mmf._ABSENT)
            )
            or not mmf.textures_semantically_equal(
                eff_b_map.get(base_name, mmf._ABSENT), van_map.get(base_name, mmf._ABSENT)
            )
        )
        c_changed = c_dec is not None and (
            c_dec[0] == "conflict"
            or not mmf.textures_semantically_equal(
                eff_a_map.get(clr_name, mmf._ABSENT), van_map.get(clr_name, mmf._ABSENT)
            )
            or not mmf.textures_semantically_equal(
                eff_b_map.get(clr_name, mmf._ABSENT), van_map.get(clr_name, mmf._ABSENT)
            )
        )
        if not (has_any_clr or b_changed or c_changed):
            continue

        b_vt = van_map.get(base_name, mmf._ABSENT)
        b_at = eff_a_map.get(base_name, mmf._ABSENT)
        b_bt = eff_b_map.get(base_name, mmf._ABSENT)
        c_vt = van_map.get(clr_name, mmf._ABSENT)
        c_at = eff_a_map.get(clr_name, mmf._ABSENT)
        c_bt = eff_b_map.get(clr_name, mmf._ABSENT)

        b_dk, b_cid = _side_decision_kind(in_van, core.in_a, core.in_b, b_dec, b_vt, b_at, b_bt)
        c_dk, c_cid = _side_decision_kind(in_van, core.in_a, core.in_b, c_dec, c_vt, c_at, c_bt)

        job_pairs[base_name] = IconJobLayerSnapshot(
            base_name=base_name,
            clr_name=clr_name,
            base_vanilla=_build_summary_for_side(base_name, in_van, b_vt, b_vt, is_base=True),
            base_a=_build_summary_for_side(base_name, core.in_a, b_vt, b_at, is_base=False),
            base_b=_build_summary_for_side(base_name, core.in_b, b_vt, b_bt, is_base=False),
            clr_vanilla=_build_summary_for_side(clr_name, in_van, c_vt, c_vt, is_base=True),
            clr_a=_build_summary_for_side(clr_name, core.in_a, c_vt, c_at, is_base=False),
            clr_b=_build_summary_for_side(clr_name, core.in_b, c_vt, c_bt, is_base=False),
            base_decision_kind=b_dk,
            clr_decision_kind=c_dk,
            base_conflict_id=b_cid,
            clr_conflict_id=c_cid,
            vanilla_had_base=(base_name in van_map),
            vanilla_had_clr=(clr_name in van_map),
        )

    issues = evaluate_job_layer_integrity(job_pairs, choices={})
    return job_pairs, tuple(issues), len(van_pairs), len(van_standalone)


def _pick_summary_for_decision(
    dk: str,
    cid: str | None,
    van_s: IconTextureSummary | None,
    a_s: IconTextureSummary | None,
    b_s: IconTextureSummary | None,
    choices: dict[str, str],
) -> tuple[IconTextureSummary | None, str, bool]:
    """Return `(effective_summary, effective_source_tag, is_unresolved)`.

    `effective_source_tag` in `{"van", "a", "b", "same", "del", "unresolved"}`.
    """
    if dk == "conflict":
        ch = choices.get(cid) if cid else None
        if ch == CHOICE_A:
            return (a_s if (a_s and a_s.has_texture) else None), ("a" if (a_s and a_s.has_texture) else "del"), False
        if ch == CHOICE_B:
            return (b_s if (b_s and b_s.has_texture) else None), ("b" if (b_s and b_s.has_texture) else "del"), False
        if ch == CHOICE_BASE:
            return (van_s if (van_s and van_s.has_texture) else None), ("van" if (van_s and van_s.has_texture) else "del"), False
        return None, "unresolved", True
    if dk == "fixed_van":
        return (van_s if (van_s and van_s.has_texture) else None), ("van" if (van_s and van_s.has_texture) else "del"), False
    if dk == "fixed_a":
        return (a_s if (a_s and a_s.has_texture) else None), ("a" if (a_s and a_s.has_texture) else "del"), False
    if dk == "fixed_b":
        return (b_s if (b_s and b_s.has_texture) else None), ("b" if (b_s and b_s.has_texture) else "del"), False
    if dk == "fixed_same":
        return (a_s if (a_s and a_s.has_texture) else None), ("same" if (a_s and a_s.has_texture) else "del"), False
    return None, "del", False


def _choice_hint_for_pair(snap: IconJobLayerSnapshot) -> str:
    parts: list[str] = []
    if snap.base_conflict_id:
        parts.append(f"可调整 {snap.base_name} 的选择(A/B/BASE)")
    if snap.clr_conflict_id:
        parts.append(f"可调整 {snap.clr_name} 的选择(A/B/BASE)")
    return "，或".join(parts) if parts else "当前为自动结果，请修正对应源 Mod 的该层贴图"


def evaluate_job_layer_integrity(
    job_pairs: dict[str, IconJobLayerSnapshot],
    choices: dict[str, str],
) -> list[IconJobLayerIssue]:
    """Evaluate base + `*_Clr` pair integrity for the given conflict `choices`.

    Rules (GOAL Section 3.2):
    - Legal vanilla standalone base sprites and pure new standalone base sprites pass silently.
    - Cross-source mix (base changed by A-only, `_Clr` changed by B-only or vice versa) -> warning.
    - Existing pair where `_Clr` is deleted while base remains -> warning.
    - New orphan `_Clr` (final has `_Clr` without base, and vanilla did NOT already have orphan `_Clr`) -> blocker.
    - Pair dimension mismatch (final has both with different width/height, when not unchanged vanilla) -> blocker.
    - If either layer has a conflict (`base_conflict_id` or `clr_conflict_id`), `resolvable_by_choice=True`
      so analysis does not permanently lock out the user from fixing it.
    """
    issues: list[IconJobLayerIssue] = []
    for base_name in sorted(job_pairs):
        snap = job_pairs[base_name]
        b_eff, b_src, b_unres = _pick_summary_for_decision(
            snap.base_decision_kind, snap.base_conflict_id,
            snap.base_vanilla, snap.base_a, snap.base_b, choices,
        )
        c_eff, c_src, c_unres = _pick_summary_for_decision(
            snap.clr_decision_kind, snap.clr_conflict_id,
            snap.clr_vanilla, snap.clr_a, snap.clr_b, choices,
        )
        cids = tuple(c for c in (snap.base_conflict_id, snap.clr_conflict_id) if c)
        resolvable = bool(cids)
        # Skip concrete pair check while a layer is still unresolved (will be checked post-choice at export)
        if b_unres or c_unres:
            continue

        van_was_orphan_clr = snap.vanilla_had_clr and not snap.vanilla_had_base
        van_had_pair = snap.vanilla_had_base and snap.vanilla_had_clr
        b_exists = b_eff is not None and b_eff.has_texture
        c_exists = c_eff is not None and c_eff.has_texture

        # 1. Cross-source mix warning
        if b_exists and c_exists and {b_src, c_src} == {"a", "b"}:
            b_lbl = "Mod A" if b_src == "a" else "Mod B"
            c_lbl = "Mod A" if c_src == "a" else "Mod B"
            issues.append(
                IconJobLayerIssue(
                    severity="warning",
                    issue_kind="cross_source_mix",
                    base_name=snap.base_name,
                    clr_name=snap.clr_name,
                    message=(
                        f"兵种图标跨来源混合：{snap.base_name} 来自 {b_lbl}，"
                        f"着色层 {snap.clr_name} 来自 {c_lbl}；请在预览中确认合成效果。"
                    ),
                    resolvable_by_choice=resolvable,
                    conflict_ids=cids,
                )
            )

        # 2. New orphan _Clr -> blocker
        if c_exists and not b_exists and not van_was_orphan_clr:
            hint = _choice_hint_for_pair(snap)
            issues.append(
                IconJobLayerIssue(
                    severity="blocker",
                    issue_kind="orphan_clr_new",
                    base_name=snap.base_name,
                    clr_name=snap.clr_name,
                    message=(
                        f"兵种图标新产生孤立着色层：{snap.clr_name} 存在但主图 {snap.base_name} 缺失；"
                        f"{hint}。"
                    ),
                    resolvable_by_choice=resolvable,
                    conflict_ids=cids,
                )
            )
            continue

        # 3. Existing pair deleted _Clr while base remains -> warning
        if van_had_pair and b_exists and not c_exists:
            issues.append(
                IconJobLayerIssue(
                    severity="warning",
                    issue_kind="clr_deleted",
                    base_name=snap.base_name,
                    clr_name=snap.clr_name,
                    message=(
                        f"兵种图标已有配对的着色层被删除：{snap.clr_name} 已移除，"
                        f"仅保留主图 {snap.base_name}，可能影响阵营着色效果。"
                    ),
                    resolvable_by_choice=resolvable,
                    conflict_ids=cids,
                )
            )
            continue

        # 4. Pair dimension mismatch -> blocker (unless completely unchanged from vanilla)
        if b_exists and c_exists and b_eff is not None and c_eff is not None:
            if (b_eff.width, b_eff.height) != (c_eff.width, c_eff.height):
                both_van = (b_src == "van" and c_src == "van")
                if not both_van:
                    hint = _choice_hint_for_pair(snap)
                    issues.append(
                        IconJobLayerIssue(
                            severity="blocker",
                            issue_kind="dim_mismatch",
                            base_name=snap.base_name,
                            clr_name=snap.clr_name,
                            message=(
                                f"兵种图标配对尺寸不兼容：{snap.base_name} ({b_eff.width}×{b_eff.height}) 与 "
                                f"着色层 {snap.clr_name} ({c_eff.width}×{c_eff.height}) 尺寸不一致；{hint}。"
                            ),
                            resolvable_by_choice=resolvable,
                            conflict_ids=cids,
                        )
                    )
    return issues


def analyze_icon_merge(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    *,
    icon_zh_lookup: Callable[[str], str | None] | None = None,
) -> IconAnalysisResult:
    """Analyze a single `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst` archive without retaining pixel blobs."""
    canon_rel = canonical_icon_arc_rel(rel_path)
    pkind = icon_pack_kind(canon_rel)
    core = mmf._plan_face_core(
        rel_path,
        van_bytes,
        a_bytes,
        b_bytes,
        conflict_id_fn=make_icon_conflict_id,
        pack_stem_fn=icon_pack_stem,
        domain_label="图标",
        status_prefix="icon",
        merge_strategy="merge_icon",
        row_display_fn=icon_zh_lookup,
    )
    van_names = frozenset(core.van_arc.bntx.texture_by_name.keys()) if core.van_arc is not None else frozenset()
    a_names = frozenset(core.a_arc.bntx.texture_by_name.keys()) if core.a_arc is not None else frozenset()
    b_names = frozenset(core.b_arc.bntx.texture_by_name.keys()) if core.b_arc is not None else frozenset()

    job_pairs: dict[str, IconJobLayerSnapshot] = {}
    job_issues: tuple[IconJobLayerIssue, ...] = ()
    vp_cnt = 0
    vs_cnt = 0
    if pkind == "job" and core.strategy != "blocked":
        job_pairs, job_issues, vp_cnt, vs_cnt = _extract_job_pairs_from_core(core)

    return IconAnalysisResult(
        rel_path=rel_path,
        pack_kind=pkind,
        in_vanilla=core.in_vanilla,
        in_a=core.in_a,
        in_b=core.in_b,
        unchanged=core.unchanged,
        strategy=core.strategy,
        records=core.records,
        notes=list(core.notes),
        vanilla_tex_count=len(van_names),
        a_tex_count=len(a_names),
        b_tex_count=len(b_names),
        vanilla_tex_names=van_names,
        a_tex_names=a_names,
        b_tex_names=b_names,
        job_pairs=job_pairs,
        job_issues=job_issues,
        job_pair_count_vanilla=vp_cnt,
        job_standalone_count_vanilla=vs_cnt,
    )


def build_merged_icon_arc(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    choices: dict[str, str],
) -> IconBuildResult:
    """Apply user conflict choices and build/reuse the merged `Icon_*.arc.zst` archive + expected manifest."""
    core = mmf._plan_face_core(
        rel_path,
        van_bytes,
        a_bytes,
        b_bytes,
        conflict_id_fn=make_icon_conflict_id,
        pack_stem_fn=icon_pack_stem,
        domain_label="图标",
        status_prefix="icon",
        merge_strategy="merge_icon",
    )
    return mmf._build_merged_arc_from_core(core, choices)


def verify_icon_arc_readback(
    rel_path: str,
    staged_path: Path | None,
    build_res: IconBuildResult,
    *,
    van_path: Path | None = None,
) -> None:
    """Independently re-read and verify a staged `Icon_*.arc.zst` (or omitted vanilla baseline) from disk."""
    mmf.verify_face_arc_readback(
        rel_path,
        staged_path,
        build_res,
        van_path=van_path,
        label="图标",
    )


def decode_icon_texture_from_disk(
    arc_path: Path,
    sarc_entry: str,
    raw_texture_name: str,
    *,
    rel_path: str = "",
    side_label: str = "",
    expected_file_sha256: str | None = None,
) -> DecodedIconPreview:
    """Strictly read ONE texture from ONE icon archive on disk and decode to PIL RGBA."""
    return mmf.decode_face_texture_from_disk(
        arc_path,
        sarc_entry,
        raw_texture_name,
        rel_path=rel_path,
        side_label=side_label,
        expected_file_sha256=expected_file_sha256,
        label="图标",
    )


# ---------------------------------------------------------------------------
# Post-Merge Reference Integrity Validation (Explicit vs Inferred vs Historical)
# ---------------------------------------------------------------------------

def validate_icon_bin_references(
    pack_kind: str,
    arc_rel: str,
    van_tex_names: frozenset[str] | None,
    final_tex_names: frozenset[str],
    bin_pairs: list[tuple[str, str, bool, gb.BinFile | None, gb.BinFile | None]],
    *,
    conflict_hint_fn: Callable[[str], str] | None = None,
    van_fallback_arc_textures: dict[str, frozenset[str]] | None = None,
    final_fallback_arc_textures: dict[str, frozenset[str]] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Validate final effective BIN references against final effective icon texture set.

    `bin_pairs`: list of `(source_bin, table_name, is_dlc, vanilla_bf, final_bf)`.
    Returns `(errors, warnings, warning_details)`.

    Guarantees (GOAL Section 3.2):
    - Newly broken explicit references (vanilla explicit hit deleted/abandoned, newly added row
      pointing to missing explicit icon, or edited explicit token pointing to missing icon) are
      ALWAYS blocked — even if auto fallback matches another texture!
    - Unchanged historical missing explicit references are NOT newly blocked.
    - Pure auto/inferred fallback shifts or job variant uncertainties emit locatable warnings.
    """
    errors: list[str] = []
    warnings: list[str] = []
    warning_details: list[str] = []
    van_set = van_tex_names if van_tex_names is not None else frozenset()
    van_resolver = (
        _IsolatedIconArcResolver(
            arc_rel,
            van_set,
            fallback_arc_textures=van_fallback_arc_textures,
        )
        if van_tex_names is not None
        else None
    )
    fin_resolver = _IsolatedIconArcResolver(
        arc_rel,
        final_tex_names,
        fallback_arc_textures=final_fallback_arc_textures,
    )

    def _resolve_one(res: _IsolatedIconArcResolver, rid: str, vals: dict[str, Any]) -> tuple[str | None, str, str]:
        if pack_kind == "item":
            return res.resolve_item_icon_detail(
                rid,
                icon_name=str(vals.get("アイコン名") or ""),
                kind=int(vals.get("種類", 15)),
                use=int(vals.get("用途", 0)),
                category=int(vals.get("カテゴリ", 0)),
                rarity=int(vals.get("レア度", 0)),
            )
        if pack_kind == "skill":
            return res.resolve_skill_icon_detail(
                rid,
                disp_icon=str(vals.get("表示アイコン") or ""),
                state_icon=str(vals.get("状態アイコン") or ""),
            )
        return res.resolve_job_icon_detail(
            rid,
            icon_name=str(vals.get("アイコン名") or ""),
            sex=int(vals.get("性別", 0)),
            arc_rel=ICON_JOB_ARC_REL,
        )

    broken_explicit_by_tex: dict[str, list[str]] = {}
    auto_shift_warns: list[str] = []
    variant_shift_warns: list[str] = []

    for src_bin, table_name, is_dlc, van_bf, fin_bf in bin_pairs:
        dlc_tag = "[DLC]" if is_dlc else ""
        if van_bf is None and fin_bf is None:
            continue
        if van_bf is not None:
            vtbl_chk = van_bf.table(table_name)
            if vtbl_chk is None:
                errors.append(
                    f"{src_bin}{dlc_tag} 原版依赖表已存在但缺少目标表「{table_name}」，无法完整校验图标引用"
                )
                continue
            v_schema_errs = validate_icon_table_schema(
                pack_kind, vtbl_chk, src_bin, is_dlc=is_dlc, stage_label="原版"
            )
            if v_schema_errs:
                errors.extend(v_schema_errs)
                continue
        if fin_bf is None:
            errors.append(
                f"{src_bin}{dlc_tag} 原版依赖表存在但无法取得最终有效表，无法完整校验图标引用"
            )
            continue
        fin_tbl = fin_bf.table(table_name)
        if fin_tbl is None:
            errors.append(
                f"{src_bin}{dlc_tag} 最终依赖表已存在但缺少目标表「{table_name}」，无法完整校验图标引用"
            )
            continue
        f_schema_errs = validate_icon_table_schema(
            pack_kind, fin_tbl, src_bin, is_dlc=is_dlc, stage_label="最终"
        )
        if f_schema_errs:
            errors.extend(f_schema_errs)
            continue
        van_rows_by_key: dict[str, dict[str, Any]] = {}
        if van_bf is not None:
            vtbl = van_bf.table(table_name)
            assert vtbl is not None
            for vr in vtbl.rows:
                if vr.key:
                    van_rows_by_key[str(vr.key)] = vr.values

        for row in fin_tbl.rows:
            rid = str(row.key or "")
            if not rid:
                continue
            fvals = row.values
            f_tex, f_mode, f_miss = _resolve_one(fin_resolver, rid, fvals)
            f_exp_tok = _row_explicit_token(pack_kind, fvals)
            vvals = van_rows_by_key.get(rid)
            if vvals is not None:
                v_exp_tok = _row_explicit_token(pack_kind, vvals)
                if van_resolver is not None:
                    v_tex, v_mode, _v_miss = _resolve_one(van_resolver, rid, vvals)
                else:
                    v_tex, v_mode = None, ""
            else:
                v_tex, v_mode, v_exp_tok = None, "", ""

            # 1. Explicit dangling / fallback check (cannot be masked by auto fallback or PNG!)
            if f_mode in ("missing_explicit", "explicit_fallback"):
                is_new_broken = False
                reason_tag = ""
                if vvals is None:
                    is_new_broken = True
                    reason_tag = "新增行"
                elif v_mode == "explicit":
                    is_new_broken = True
                    reason_tag = f"原版显式命中 {v_tex} 已失效"
                elif f_exp_tok != v_exp_tok:
                    is_new_broken = True
                    reason_tag = f"显式字段变更 ({v_exp_tok or '空'} → {f_exp_tok})"

                if is_new_broken:
                    fb_note = f"（虽自动回退至 {f_tex}，仍不可掩盖显式引用缺失）" if f_mode == "explicit_fallback" else ""
                    dlc_tag = "[DLC]" if is_dlc else ""
                    key_lbl = v_tex or f_miss or f_exp_tok
                    hint = conflict_hint_fn(key_lbl) if conflict_hint_fn else ""
                    hint_txt = f"；{hint}" if hint else ""
                    msg = (
                        f"{src_bin}{dlc_tag} [{table_name}/{rid}] 悬空显式图标引用：{f_miss or f_exp_tok}"
                        f"（{reason_tag}）{fb_note}{hint_txt}"
                    )
                    errors.append(msg)
                    broken_explicit_by_tex.setdefault(key_lbl, []).append(rid)
                elif vvals is not None and v_mode == "auto" and v_tex and v_tex != f_tex:
                    dlc_tag = "[DLC]" if is_dlc else ""
                    auto_shift_warns.append(
                        f"{src_bin}{dlc_tag} [{table_name}/{rid}] 推断图标变更：{v_tex} → {f_tex or '无命中'}"
                    )
                continue

            # 2. Pure auto/inferred change or fallback warning (non-blocking)
            if vvals is not None and v_mode == "auto" and v_tex and v_tex != f_tex:
                dlc_tag = "[DLC]" if is_dlc else ""
                auto_shift_warns.append(
                    f"{src_bin}{dlc_tag} [{table_name}/{rid}] 推断图标变更：{v_tex} → {f_tex or '无命中'}"
                )
            # 3. Job explicit variant shift warning (non-blocking, e.g. 男→女 / 小 / 下馬)
            elif (
                pack_kind == "job"
                and vvals is not None
                and v_mode == "explicit"
                and f_mode == "explicit"
                and v_tex
                and f_tex
                and v_tex != f_tex
                and f_exp_tok == v_exp_tok
            ):
                shift_lbl = _describe_job_variant_shift(v_tex, f_tex)
                variant_shift_warns.append(
                    f"{src_bin} [{table_name}/{rid}] 显式图标命中{shift_lbl}（字段={f_exp_tok}）：{v_tex} → {f_tex}"
                )

    if variant_shift_warns:
        preview = "；".join(variant_shift_warns[:5])
        suffix = f"…等共 {len(variant_shift_warns)} 项" if len(variant_shift_warns) > 5 else ""
        warnings.append(
            f"{icon_pack_label(arc_rel)} 显式命中变体发生变化（{len(variant_shift_warns)} 项，不阻断导出）：{preview}{suffix}"
        )
        warning_details.extend(variant_shift_warns)

    if auto_shift_warns:
        preview = "；".join(auto_shift_warns[:5])
        suffix = f"…等共 {len(auto_shift_warns)} 项" if len(auto_shift_warns) > 5 else ""
        warnings.append(
            f"{icon_pack_label(arc_rel)} 推断匹配发生变化（{len(auto_shift_warns)} 项，不阻断导出）：{preview}{suffix}"
        )
        warning_details.extend(auto_shift_warns)

    return errors, warnings, warning_details


# ---------------------------------------------------------------------------
# Display & Search Formatting Helpers
# ---------------------------------------------------------------------------

def format_icon_row_display(
    texture_name: str,
    pack_kind: str,
    refs: list[IconRefTarget] | None,
) -> str:
    """Format main table object column without attributing shared icons to a single object."""
    role_sfx = ""
    if pack_kind == "job" and is_job_clr_texture_name(texture_name):
        role_sfx = " [着色层]"
    if not refs:
        return f"{texture_name}{role_sfx}"
    # Deduplicate by canonical (bin_path_low, table_name, row_id)
    uniq: dict[tuple[str, str, str], IconRefTarget] = {}
    for rf in refs:
        uniq.setdefault(rf.unique_key, rf)
    if len(uniq) == 1:
        only = next(iter(uniq.values()))
        if only.row_name_zh:
            return f"{only.row_name_zh} · {texture_name}{role_sfx}"
        return f"{texture_name}{role_sfx} ({only.row_id})"
    return f"{texture_name}{role_sfx}（共享 {len(uniq)} 项）"


def format_icon_refs_summary(refs: list[IconRefTarget] | None) -> str:
    """Concise base vs DLC breakdown for detail pane."""
    if not refs:
        return "无关联对象（未在当前读取的基础/DLC 表中命中，仍可正常合并）"
    base_cnt = 0
    dlc_cnt = 0
    mode_counts: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()
    by_bin: Counter[str] = Counter()
    for rf in refs:
        key = rf.unique_key
        if key in seen:
            continue
        seen.add(key)
        if rf.is_dlc:
            dlc_cnt += 1
        else:
            base_cnt += 1
        by_bin[rf.source_bin] += 1
        mode_counts[rf.match_mode_label] += 1
    bins_txt = "，".join(f"{b}: {c}" for b, c in sorted(by_bin.items()))
    modes_txt = "，".join(f"{m}: {c}" for m, c in sorted(mode_counts.items()))
    return f"关联对象共 {len(seen)} 项（基础表 {base_cnt} / DLC {dlc_cnt} | {bins_txt} | 匹配：{modes_txt}）"


def format_icon_refs_detail(refs: list[IconRefTarget] | None, *, max_items: int | None = 80) -> list[str]:
    """Return formatted lines listing unique associated objects, sources, and match basis.

    When `max_items is None`, outputs ALL associated objects (used by the full-value dialog).
    """
    if not refs:
        return ["关联对象：未命中（仍允许合并）"]
    uniq: list[IconRefTarget] = []
    seen: set[tuple[str, str, str]] = set()
    for rf in refs:
        key = rf.unique_key
        if key in seen:
            continue
        seen.add(key)
        uniq.append(rf)
    lines = [format_icon_refs_summary(uniq)]
    lines.append("说明：关联规则复用编辑器 game_assets.py 推断逻辑，不代表游戏内部最终显示规则。")
    display_slice = uniq if max_items is None else uniq[:max_items]
    for rf in display_slice:
        zh_part = f" ({rf.row_name_zh})" if rf.row_name_zh else ""
        exp_part = f" [字段={rf.explicit_token}]" if rf.explicit_token else ""
        var_part = f" [{rf.variant_note}]" if rf.variant_note else ""
        dlc_part = "[DLC] " if rf.is_dlc else ""
        if rf.side_details:
            unique_modes = {(m, e, v) for _s, m, e, v in rf.side_details}
            sides_txt = "/".join(s for s, _m, _e, _v in rf.side_details)
            if len(unique_modes) == 1:
                match_txt = f"来源={sides_txt} | {rf.match_mode_label}{exp_part}{var_part}"
            else:
                parts = []
                for s_lbl, m_lbl, e_tok, v_note in rf.side_details:
                    ep = f" 字段={e_tok}" if e_tok else ""
                    vp = f" {v_note}" if v_note else ""
                    parts.append(f"{s_lbl}:{m_lbl}{ep}{vp}")
                match_txt = " | ".join(parts)
        else:
            match_txt = f"{rf.match_mode_label}{exp_part}{var_part}"
        lines.append(f"  - {dlc_part}{rf.source_bin}: {rf.row_id}{zh_part} | {match_txt}")
    if max_items is not None and len(uniq) > max_items:
        lines.append(f"  …其余 {len(uniq) - max_items} 项已省略（双击行打开「完整内容」可查看全部 {len(uniq)} 项）")
    return lines


def icon_search_terms(
    rel_path: str,
    texture_name: str,
    refs: list[IconRefTarget] | None,
) -> list[str]:
    """Return extra searchable terms for the GUI keyword filter."""
    terms = [
        icon_pack_stem(rel_path),
        icon_pack_label(rel_path),
        texture_name,
    ]
    if is_job_clr_texture_name(texture_name):
        terms.append("着色层")
        terms.append(job_pair_base_name(texture_name))
    if refs:
        seen: set[tuple[str, str, str]] = set()
        for rf in refs:
            key = rf.unique_key
            if key in seen:
                continue
            seen.add(key)
            terms.append(rf.row_id)
            if rf.row_name_zh:
                terms.append(rf.row_name_zh)
            terms.append(rf.source_bin)
            if rf.explicit_token:
                terms.append(rf.explicit_token)
    return terms
