"""mod_ref_index.py - Headless (Tk-free) layered reverse-reference index engine.

Strictly read-only Phase 1 query engine for FEFW Mod Workbench:
- 3-layer overlay: live dirty/loaded session memory > Mod disk > vanilla baseline
  (supports both RomFS `romfs/` and G0 `g0-data/` layouts via `mod_project`).
- Scans all parseable `GameData/*.bin` (including `*_P0.bin` / `*_P1.bin`),
  `GameData/Dispos/*.bin`, `GameData/HubDispos/*.bin`, and core MSBT files.
- Gracefully skips non-table or corrupt binaries (e.g. `GameData/Gmap/Data.bin`)
  into `skipped_files` without interrupting the build.
- Supports all 6 entity classes (`IID_`, `SID_`, `PID_`, `JID_`, `LID_`, `AID_`),
  MSBT key reverse lookup & sharing, `Growth.bin` unprefixed tokens, `AID_` 2-hop
  links, G0 convention naming links, and exact token-boundary matching.
- Never initializes unopened editor sessions, never writes files, never mutates
  session dirty flags, and never imports Tkinter.
"""
from __future__ import annotations

from collections import defaultdict
from types import MappingProxyType, SimpleNamespace
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable

import fefw_core as core
import gamedata_bin as gb
import mod_project as mp
import msbt

HERE = Path(__file__).resolve().parent


def _find_msg_file(root: Path | None, filename: str, *, lang: str = "CNzh") -> Path | None:
    """Locate `<filename>` without importing `mod_session_base` (avoids standalone import cycle)."""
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


def _growth_token_to_jid(tok: str) -> str:
    s = tok.strip()
    if not s:
        return ""
    return s if s.startswith("JID_") else f"JID_{s}"


def _growth_token_to_iid(tok: str) -> str:
    s = tok.strip()
    if not s or s == "なし":
        return ""
    return s if s.startswith("IID_") else f"IID_{s}"

ENTITY_TYPES: tuple[str, ...] = ("IID", "SID", "PID", "JID", "LID", "AID")
ENTITY_PREFIXES: tuple[str, ...] = tuple(f"{t}_" for t in ENTITY_TYPES)
ENTITY_TYPE_LABELS: dict[str, str] = {
    "ALL": "全部",
    "IID": "道具",
    "SID": "特技",
    "PID": "角色",
    "JID": "兵种",
    "LID": "军团",
    "AID": "外观",
}

SOURCE_LAYER_LABELS: dict[str, str] = {
    "memory": "内存未保存",
    "mod": "Mod磁盘",
    "vanilla": "原版",
}

DIRECTION_LABELS: dict[str, str] = {
    "forward": "↗ 关联",
    "reverse": "↙ 被引用",
    "shared": "⇄ 共享",
}

CORE_MSBT_NAMES: tuple[str, ...] = (
    "Item.msbt.zst",
    "Skill.msbt.zst",
    "Job.msbt.zst",
    "Ride.msbt.zst",
    "Person.msbt.zst",
    "Roster.msbt.zst",
    "Legion.msbt.zst",
    "BattleTitle.msbt.zst",
    "Subquest.msbt.zst",
    "Facility.msbt.zst",
    "Terrain.msbt.zst",
    "Clan.msbt.zst",
)

_SENTINEL_EXACT = frozenset({
    "",
    ">",
    "IID_無し",
    "SID_無し",
    "PID_無し",
    "JID_無し",
    "LID_無し",
    "AID_無し",
    "なし",
})

_BACKUP_SUFFIX_RE = re.compile(r"\.bak\d*$", re.IGNORECASE)
_MSBT_KEY_PREFIXES = (
    "MIID_",
    "MSID_",
    "MPID_",
    "MJID_",
    "MLID_",
    "MRID_",
    "MID_",
    "M_",
    "MAID_",
)

_AID_TWO_HOP_FILES = frozenset({
    "AssetTable.bin",
    "AssetTable_P0.bin",
    "AssetTable_P1.bin",
    "Profile.bin",
    "FacilityScene.bin",
})

_SEMANTIC_CATEGORY_ORDER: dict[str, int] = {
    "角色使用": 10,
    "商店与抽奖": 20,
    "锻造与修理": 30,
    "关联特技与战技": 40,
    "兵种与军团": 50,
    "敌人与关卡": 60,
    "据点与设施": 70,
    "任务与奖励": 80,
    "外观与资源": 90,
    "相关文本与图标": 100,
    "其他只读表": 110,
}

# Semantic stage-grouped categories (2-level collapse in UI)
STAGE_GROUPED_CATEGORIES = frozenset({"敌人与关卡", "据点与设施"})

_MSBT_FIELDS = frozenset({"名前", "ヘルプ", "偽名", "タイトル名", "説明", "名称", "フレーバー"})


# ---------------------------------------------------------------------------
# Public immutable data models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RefJumpTarget:
    """Structured navigation target for cross-editor or browse jumping."""

    mode: str  # "item_edit" | "skill_edit" | "job_edit" | "person_edit" | "map_edit" | "browse"
    subview: str = ""
    entity_id: str = ""
    file_rel: str = ""
    table: str = ""
    group: str = ""
    row_key: str = ""
    row_idx: int | None = None
    field: str = ""
    dispos_name: str = ""


@dataclass(frozen=True)
class RefHit:
    """Immutable single reference hit (forward, reverse, or shared)."""

    entity_id: str
    direction: str  # "forward" | "reverse" | "shared"
    category: str
    source_layer: str  # "memory" | "mod" | "vanilla"
    file_rel: str
    table: str
    group: str
    row_key: str
    row_idx: int | None
    field: str
    value_preview: str
    label: str
    stage_id: str
    jump_target: RefJumpTarget
    is_readonly_or_dlc: bool = False
    via_aid: str = ""
    msbt_key: str = ""
    msbt_text: str = ""


@dataclass(frozen=True)
class EntityRecord:
    """Lightweight catalog record for one indexed game entity."""

    entity_id: str
    entity_type: str  # "IID" | "SID" | "PID" | "JID" | "LID" | "AID"
    name_zh: str
    source_layer: str  # "memory" | "mod" | "vanilla"
    file_rel: str
    table: str
    row_idx: int | None
    name_key: str = ""
    help_key: str = ""
    help_preview: str = ""
    aids: tuple[str, ...] = ()
    icon_meta: tuple[tuple[str, Any], ...] = ()
    jump_target: RefJumpTarget | None = None

    def icon_meta_dict(self) -> dict[str, Any]:
        return dict(self.icon_meta)


@dataclass(frozen=True)
class TemplateKey:
    kind: str
    source_file: str
    table: str
    template_id: str


KNOWN_NON_TABLE_BINS = frozenset({"Gmap/Data.bin"})


@dataclass(frozen=True)
class SkippedFileRecord:
    """Diagnostic record for a binary/MSBT skipped during index scanning."""

    file_rel: str
    source_layer: str
    reason: str

    @property
    def known_non_table(self):
        return self.file_rel in KNOWN_NON_TABLE_BINS


@dataclass(frozen=True)
class IndexStats:
    """Summary metrics from the latest index build or incremental refresh."""

    total_files_scanned: int = 0
    parsed_bin_count: int = 0
    msbt_count: int = 0
    skipped_count: int = 0
    entity_count: int = 0
    last_build_ms: float = 0.0
    last_refresh_ms: float = 0.0
    last_refresh_files: tuple[str, ...] = ()
    build_mode: str = "idle"  # "idle" | "full" | "incremental"


@dataclass(frozen=True)
class EntityQueryResult:
    """Bidirectional query result for a single entity ID."""

    entity: EntityRecord | None
    entity_id: str
    forward: tuple[RefHit, ...]
    reverse: tuple[RefHit, ...]
    shared: tuple[RefHit, ...]
    all_hits: tuple[RefHit, ...]


@dataclass(frozen=True)
class LoadedSessionsSnapshot:
    """Optional references to already-loaded editor sessions (never auto-created)."""

    item_skill_session: Any | None = None
    job_session: Any | None = None
    person_session: Any | None = None
    map_session: Any | None = None


# ---------------------------------------------------------------------------
# Internal lightweight fragment caches (no BinFile retained!)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _RawEntityDef:
    entity_id: str
    entity_type: str
    source_layer: str
    file_rel: str
    table: str
    row_idx: int
    name_key: str
    help_key: str
    aids: tuple[str, ...]
    icon_meta: tuple[tuple[str, Any], ...]
    lottery_group: str
    forward_tokens: tuple[tuple[str, str, str], ...]  # (field, target_token, value_preview)
    msbt_links: tuple[tuple[str, str], ...]  # (field, msbt_key)


@dataclass(frozen=True)
class _RawRefEdge:
    target_id: str
    source_layer: str
    file_rel: str
    table: str
    group: str
    row_key: str
    row_idx: int | None
    field: str
    value_preview: str
    unprefixed_growth: bool = False


@dataclass(frozen=True)
class _RawMsbtUse:
    msbt_key: str
    source_layer: str
    file_rel: str
    table: str
    group: str
    row_key: str
    row_idx: int | None
    field: str


@dataclass(frozen=True)
class _FileFragment:
    file_rel: str
    source_layer: str
    sig: Any
    defs: tuple[_RawEntityDef, ...]
    refs: tuple[_RawRefEdge, ...]
    msbt_uses: tuple[_RawMsbtUse, ...]
    battlefield_rows: tuple[tuple[str, str, str, str], ...] = ()  # (stage_id, title_key, dispos, dispos_open)
    lottery_group_counts: tuple[tuple[str, int], ...] = ()
    glid_pairs: tuple[tuple[str, str], ...] = ()  # (glid, pid)
    diagnostics: tuple[str, ...] = ()
    error: str = ""
    templates: tuple = ()
    appearance_rows: tuple = ()


# ---------------------------------------------------------------------------
# Token & classification helpers
# ---------------------------------------------------------------------------

def _is_sentinel(tok: str) -> bool:
    if not tok or tok in _SENTINEL_EXACT:
        return True
    if tok.startswith(">"):
        return True
    for pfx in ENTITY_PREFIXES:
        if tok.startswith(pfx + ">"):
            return True
    return False


def _entity_type_of(tok: str) -> str:
    for pfx, et in zip(ENTITY_PREFIXES, ENTITY_TYPES):
        if tok.startswith(pfx):
            return et
    return ""


def _extract_tokens_from_leaf(text: str) -> list[str]:
    """Extract exact entity tokens from a leaf string value (no substring matching)."""
    s = text.strip()
    if not s:
        return []
    parts = [p.strip() for p in s.split(",")] if "," in s else [s]
    out: list[str] = []
    for part in parts:
        tok = part.lstrip("!").strip()
        if not tok or " " in tok or "\t" in tok or "\n" in tok:
            continue
        if not tok.startswith(ENTITY_PREFIXES):
            continue
        if _is_sentinel(tok):
            continue
        out.append(tok)
    return out


def _walk_entity_tokens(val: Any) -> list[str]:
    """Recursively collect exact entity tokens from a field value."""
    out: list[str] = []
    if isinstance(val, str):
        out.extend(_extract_tokens_from_leaf(val))
    elif isinstance(val, (list, tuple)):
        stack: list[Any] = list(reversed(val))
        while stack:
            cur = stack.pop()
            if isinstance(cur, str):
                out.extend(_extract_tokens_from_leaf(cur))
            elif isinstance(cur, (list, tuple)):
                stack.extend(reversed(cur))
    return out


def _format_value_preview(val: Any, *, max_len: int = 120) -> str:
    if isinstance(val, str):
        txt = val
    elif isinstance(val, (list, tuple)):
        try:
            txt = json.dumps(val, ensure_ascii=False)
        except Exception:
            txt = str(val)
    elif isinstance(val, float):
        txt = f"{val:.4g}"
    else:
        txt = str(val)
    if len(txt) > max_len:
        return txt[: max_len - 1] + "…"
    return txt


def _is_dlc_or_readonly_file(file_rel: str, table: str, stems=None) -> bool:
    from mod_ref_guard import is_managed_ref_location
    return not is_managed_ref_location(file_rel, table, editable_dispos_stems=stems)


def _is_aid_two_hop_file(file_rel: str) -> bool:
    if file_rel in _AID_TWO_HOP_FILES:
        return True
    if file_rel.startswith("HubDispos/"):
        return True
    if file_rel.startswith("Timeline_") and file_rel.endswith(".bin"):
        return True
    return False


def _is_ignored_bin_path(path: Path) -> bool:
    name = path.name
    if mp.is_macos_metadata(name):
        return True
    lower = name.lower()
    if _BACKUP_SUFFIX_RE.search(name):
        return True
    if lower in ("resources.bin",):
        return True
    if lower.endswith((".plan", ".tmp", ".swp", ".lock")):
        return True
    return False


def _file_stat_sig(path: Path | None) -> tuple[str, int, int, int, int, int, bytes] | None:
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        st = path.stat()
        digest = hashlib.blake2b(path.read_bytes(), digest_size=16).digest()
        return (str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size, digest)
    except OSError:
        return None


def _make_jump_target(
    file_rel: str,
    table: str,
    group: str = "",
    row_key: str = "",
    row_idx: int | None = None,
    field: str = "",
) -> RefJumpTarget:
    if file_rel == "Item.bin":
        if table == "アイテム":
            return RefJumpTarget("item_edit", "item", row_key, file_rel, table, group, row_key, row_idx, field)
        if table == "店":
            return RefJumpTarget("item_edit", "shop", "", file_rel, table, group, row_key, row_idx, field)
        if table == "抽選":
            return RefJumpTarget("item_edit", "lottery", "", file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Legion.bin" and table == "軍団兵":
        return RefJumpTarget("item_edit", "legion", row_key, file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Skill.bin":
        if table == "スキル":
            return RefJumpTarget("skill_edit", "skill", row_key, file_rel, table, group, row_key, row_idx, field)
        if table == "範囲":
            return RefJumpTarget("skill_edit", "range", group, file_rel, table, group, row_key, row_idx, field)
        if table == "加護":
            return RefJumpTarget("skill_edit", "blessing", row_key, file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Job.bin":
        if table == "兵種":
            return RefJumpTarget("job_edit", "job", row_key, file_rel, table, group, row_key, row_idx, field)
        if table == "乗り物":
            return RefJumpTarget("job_edit", "ride", row_key, file_rel, table, group, row_key, row_idx, field)
        if table == "支援効果":
            return RefJumpTarget("job_edit", "support", group or row_key, file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Person.bin" and table == "個人":
        return RefJumpTarget("person_edit", "person", row_key, file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Growth.bin" and table == "技能習得":
        return RefJumpTarget("person_edit", "learnset", group, file_rel, table, group, row_key, row_idx, field)
    elif file_rel == "Growth.bin" and table == "成長リスト":
        return RefJumpTarget("person_edit", "growth", group or row_key, file_rel, table, group, row_key, row_idx, field)
    elif file_rel.startswith("Dispos/") and table == "配置":
        stem = Path(file_rel).stem
        return RefJumpTarget("map_edit", "unit", "", file_rel, table, group, row_key, row_idx, field, dispos_name=stem)
    return RefJumpTarget("browse", "", "", file_rel, table, group, row_key, row_idx, field)


def _classify_category(
    direction: str,
    file_rel: str,
    table: str,
    field: str,
    *,
    target_type: str = "",
    via_aid: str = "",
    is_msbt: bool = False,
) -> str:
    if is_msbt or direction == "shared":
        return "相关文本与图标"
    if via_aid:
        return "外观与资源"
    if file_rel.startswith("Dispos/"):
        return "敌人与关卡"
    if file_rel.startswith("HubDispos/") or file_rel in ("Facility.bin", "FacilityScene.bin", "Hub.bin"):
        return "据点与设施"
    if file_rel in ("Item.bin", "Item_P0.bin", "Item_P1.bin"):
        if table in ("店", "抽選"):
            return "商店与抽奖"
        if field in ("錬成先", "錬成素材", "修理素材", "変換先"):
            return "锻造与修理"
        if target_type == "SID" or "スキル" in field:
            return "关联特技与战技"
        if field == "アセットフラグ":
            return "外观与资源"
        if direction == "reverse" and table == "アイテム":
            return "锻造与修理"
    if file_rel in ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"):
        return "关联特技与战技"
    if file_rel in ("Person.bin", "Growth.bin", "Growth_P0.bin", "Reliance.bin", "Profile.bin"):
        return "角色使用"
    if file_rel in ("Job.bin", "JobIntro.bin", "Legion.bin"):
        return "兵种与军团"
    if file_rel in ("AssetTable.bin", "AssetTable_P0.bin", "AssetTable_P1.bin", "Costume.bin", "EffectInfo.bin", "AnimSet.bin"):
        return "外观与资源"
    if file_rel in ("Subquest.bin", "Subquest_P1.bin", "Reward.bin", "Reward_P0.bin", "Reward_P1.bin", "SideStory.bin"):
        return "任务与奖励"
    if target_type == "SID":
        return "关联特技与战技"
    if target_type == "AID":
        return "外观与资源"
    if target_type in ("JID", "LID"):
        return "兵种与军团"
    if target_type == "PID":
        return "角色使用"
    return "其他只读表"


def category_sort_key(category: str) -> tuple[int, str]:
    return (_SEMANTIC_CATEGORY_ORDER.get(category, 999), category)


# ---------------------------------------------------------------------------
# Bin fragment extractor
# ---------------------------------------------------------------------------

def _freeze_value(val: Any) -> Any:
    """Convert nested mutable Python containers into hashable tuples safely."""
    t = type(val)
    if t is int or t is str or t is float or t is bool or val is None or t is bytes:
        return val
    if t is list or t is tuple:
        return tuple(_freeze_value(x) for x in val)
    if t is dict:
        return tuple(sorted((str(k), _freeze_value(v)) for k, v in val.items()))
    if t is set or t is frozenset:
        return tuple(sorted(repr(_freeze_value(x)) for x in val))
    return repr(val)


def _bin_content_fingerprint(bf: gb.BinFile) -> Any:
    """Compute a fast structural hash of an in-memory BinFile without mutating it."""
    try:
        h = 0
        for tbl in bf.tables:
            t_items: list[Any] = [tbl.name, tbl.kind]
            if tbl.kind == 1:
                for r in tbl.rows:
                    t_items.append((r.key, tuple((k, _freeze_value(v)) for k, v in r.values.items())))
            else:
                for g in tbl.groups:
                    g_rows = tuple((r.key, tuple((k, _freeze_value(v)) for k, v in r.values.items())) for r in g.rows)
                    t_items.append((g.name, g_rows))
            h = hash((h, tuple(t_items)))
        return h
    except Exception as exc:
        # Let _prepare_live_inputs run extraction under its try/except and record into skipped_files
        return ("unhashable_bin", id(bf), type(exc).__name__, str(exc))


def _msbt_doc_fingerprint(doc: Any) -> int:
    try:
        texts = doc.get_texts(preserve_args=False)
        return hash(tuple(sorted(texts.items())))
    except Exception:
        return id(doc)


_TEMPLATE_FIELDS = {
    ("スキル", "効果範囲"): ("skill_range", "Skill.bin", "範囲"),
    ("スキル", "表示範囲"): ("skill_range", "Skill.bin", "範囲"),
    ("兵種", "乗り物"): ("job_ride", "Job.bin", "乗り物"),
    ("個人", "成長リスト"): ("person_growth_list", "Growth.bin", "成長リスト"),
    ("個人", "技能習得"): ("person_learnset", "Growth.bin", "技能習得"),
    ("個人", "アセット流用"): ("person_asset_inherit", "Person.bin", "個人"),
    ("アイテム", "抽選グループ"): ("item_lottery", "Item.bin", "抽選"),
}
_OWNER_TABLES = {"アイテム": "Item", "スキル": "Skill", "兵種": "Job", "個人": "Person"}


def _template_fields(file, table, values):
    owner = _OWNER_TABLES.get(table)
    if owner and file in (owner+".bin", owner+"_P0.bin", owner+"_P1.bin"):
        for field in ("名前", "ヘルプ"):
            val = str(values.get(field) or "").strip()
            if val and not _is_sentinel(val):
                yield field, TemplateKey("msbt_label", f"Msg/CNzh/{owner}.msbt.zst", table, val)
        for (source, field), spec in _TEMPLATE_FIELDS.items():
            if source != table:
                continue
            raw = values.get(field)
            for token in dict.fromkeys(raw if isinstance(raw, (list, tuple)) else (raw,)):
                if token and not _is_sentinel(token):
                    yield field, TemplateKey(*spec, token)
        for token in (str(values.get("アセットフラグ") or "").strip(),):
            if token.startswith("AID_"):
                yield "アセットフラグ", TemplateKey("asset_flag", "AssetTable.bin", "アセット情報", token)
    support = values.get("支援効果")
    if isinstance(support, str) and support:
        yield "支援効果", TemplateKey("job_support", "Job.bin", "支援効果", support)


def _aggregate_templates(fragments, *, appearance_cache=None):
    from person_config import PersonConfigSession
    uses = defaultdict(list)
    app_sig = tuple((rel, frag.sig, len(frag.appearance_rows))
                    for rel, frag in sorted(fragments.items()) if frag.appearance_rows)
    cached_app = None
    if appearance_cache is not None and appearance_cache[0] == app_sig:
        cached_app = appearance_cache[1]
    rows = defaultdict(list) if cached_app is None else None
    for frag in fragments.values():
        for key, edge in frag.templates:
            uses[key].append(edge)
        if rows is not None:
            for table, row in frag.appearance_rows:
                rows[table].append(row)
    if cached_app is not None:
        for key, edges in cached_app.items():
            uses[key].extend(edges)
    else:
        app_uses = defaultdict(list)
        apps = rows["容姿情報"]
        faces = {r.key: str(r.values.get("フェイス") or "").partition("_")[0] for r in apps}
        owners = {r.key: r for r in rows["個人"]}
        for pid, fid in PersonConfigSession.resolve_fids(owners.values(), rows["アセットテーブル"], apps).items():
            for kind, field, tok in (("appearance_fid", "容姿", fid), ("spine_prefix", "フェイス", faces.get(fid))):
                if tok:
                    key = TemplateKey(kind, "AssetTable.bin", "容姿情報", tok)
                    edge = _RawRefEdge(tok, owners[pid].layer, "Person.bin", "個人", "",
                                       pid, owners[pid].idx, field, tok)
                    uses[key].append(edge)
                    app_uses[key].append(edge)
        if appearance_cache is not None:
            appearance_cache[0] = app_sig
            appearance_cache[1] = {k: tuple(dict.fromkeys(v)) for k, v in app_uses.items()}
    return {k: tuple(dict.fromkeys(v)) for k, v in uses.items()}


def _extract_row_into(
    *,
    file_rel: str,
    tname: str,
    gname: str,
    ridx: int,
    rkey: str,
    vals: dict[str, Any],
    source_layer: str,
    is_item_file: bool,
    is_skill_file: bool,
    is_person_file: bool,
    is_job_file: bool,
    is_legion_file: bool,
    is_asset_file: bool,
    is_growth_file: bool,
    is_battlefield: bool,
    defs: list[_RawEntityDef],
    refs: list[_RawRefEdge],
    msbt_uses: list[_RawMsbtUse],
    bf_rows: list[tuple[str, str, str, str]],
    glid_pairs: list[tuple[str, str]],
    templates: list, appearance_rows: list,
    extra_field_vals: dict[str, Any] | None = None,
) -> None:
    if (is_person_file and tname == "個人") or (file_rel == "AssetTable.bin" and tname in ("容姿情報", "アセットテーブル")):
        fields = ("アセット流用", "アセットフラグ", "条件", "容姿", "頭モデル", "髪モデル", "体モデル", "フェイス")
        projected = {k: vals[k] for k in fields if k in vals}
        if "条件" in projected:
            projected["条件"] = tuple(tuple(c) for c in projected["条件"] or ())
        appearance_rows.append((tname, SimpleNamespace(key=rkey, values=projected, idx=ridx, layer=source_layer)))
    for data in (vals, extra_field_vals):
        if data:
            for field, key in _template_fields(file_rel, tname, data):
                templates.append((key, _RawRefEdge(key.template_id, source_layer, file_rel, tname,
                                                   gname, rkey, ridx, field, key.template_id)))
    if is_battlefield and tname == "戦場" and rkey:
        bf_rows.append((
            rkey,
            str(vals.get("タイトル名", "") or ""),
            str(vals.get("配置名", "") or ""),
            str(vals.get("開示配置", "") or ""),
        ))
    if is_person_file and tname == "個人" and rkey:
        glid_val = str(vals.get("成長リスト", "") or "").strip()
        if glid_val:
            glid_pairs.append((glid_val, rkey))

    # Entity definitions
    def_type = ""
    if is_item_file and tname == "アイテム" and rkey.startswith("IID_") and not _is_sentinel(rkey):
        def_type = "IID"
    elif is_skill_file and tname == "スキル" and rkey.startswith("SID_") and not _is_sentinel(rkey):
        def_type = "SID"
    elif is_person_file and tname == "個人" and rkey.startswith("PID_") and not _is_sentinel(rkey):
        def_type = "PID"
    elif is_job_file and tname == "兵種" and rkey.startswith("JID_") and not _is_sentinel(rkey):
        def_type = "JID"
    elif is_legion_file and tname == "軍団兵" and rkey.startswith("LID_") and not _is_sentinel(rkey):
        def_type = "LID"
    elif is_asset_file and tname == "アセット情報" and rkey.startswith("AID_") and not _is_sentinel(rkey):
        def_type = "AID"

    # Growth.bin 成長リスト unprefixed tokens
    if is_growth_file and tname == "成長リスト":
        raw_cat = vals.get("カテゴリ", -1)
        try:
            cat = int(raw_cat)
        except (TypeError, ValueError):
            cat = -1
        if cat == 0 or cat in (4, 5, 6, 7, 8):
            for fn, v in vals.items():
                if fn == "カテゴリ" or not isinstance(v, str):
                    continue
                sv = v.strip()
                if not sv or sv == "なし":
                    continue
                tok = _growth_token_to_jid(sv) if cat == 0 else _growth_token_to_iid(sv)
                if tok and not _is_sentinel(tok):
                    refs.append(_RawRefEdge(
                        target_id=tok,
                        source_layer=source_layer,
                        file_rel=file_rel,
                        table=tname,
                        group=gname,
                        row_key=rkey,
                        row_idx=ridx,
                        field=fn,
                        value_preview=sv,
                        unprefixed_growth=True,
                    ))
        return

    fwd_tokens: list[tuple[str, str, str]] = []
    msbt_links: list[tuple[str, str]] = []
    aids: list[str] = []
    seen_fwd_keys: set[tuple[str, str]] = set()
    seen_ref_keys: set[tuple[str, str]] = set()
    seen_msbt_keys: set[tuple[str, str]] = set()

    def _process_field(fn: str, v: Any, *, allow_msbt: bool) -> None:
        if not v:
            return
        if allow_msbt and isinstance(v, str):
            sv = v.strip()
            if sv and fn in _MSBT_FIELDS and sv.startswith(_MSBT_KEY_PREFIXES):
                mkey = (fn, sv)
                if mkey not in seen_msbt_keys:
                    seen_msbt_keys.add(mkey)
                    msbt_uses.append(_RawMsbtUse(
                        msbt_key=sv,
                        source_layer=source_layer,
                        file_rel=file_rel,
                        table=tname,
                        group=gname,
                        row_key=rkey,
                        row_idx=ridx,
                        field=fn,
                    ))
                    if def_type:
                        msbt_links.append((fn, sv))

        if is_person_file and tname == "個人" and fn == "技能習得":
            return
        toks = _walk_entity_tokens(v)
        if not toks:
            return
        preview = _format_value_preview(v)
        seen_field_toks: set[str] = set()
        for tok in toks:
            if fn == "アセットフラグ" and tok.startswith("AID_") and tok not in aids:
                aids.append(tok)
            if def_type and tok != rkey and tok not in seen_field_toks:
                fkey = (fn, tok)
                if fkey not in seen_fwd_keys:
                    seen_fwd_keys.add(fkey)
                    fwd_tokens.append((fn, tok, preview))
            if def_type and tok == rkey:
                continue
            if tok in seen_field_toks:
                continue
            seen_field_toks.add(tok)
            r_id_key = (fn, tok)
            if r_id_key not in seen_ref_keys:
                seen_ref_keys.add(r_id_key)
                refs.append(_RawRefEdge(
                    target_id=tok,
                    source_layer=source_layer,
                    file_rel=file_rel,
                    table=tname,
                    group=gname,
                    row_key=rkey,
                    row_idx=ridx,
                    field=fn,
                    value_preview=preview,
                ))

    for fn, v in vals.items():
        _process_field(fn, v, allow_msbt=True)
    if extra_field_vals:
        for fn, ev in extra_field_vals.items():
            # Include conflicting other-side references without duplicating identical tokens
            _process_field(fn, ev, allow_msbt=True)

    if def_type:
        icon_meta: tuple[tuple[str, Any], ...] = ()
        if def_type == "IID":
            icon_meta = (
                ("icon_name", str(vals.get("アイコン名", "") or "")),
                ("kind", int(vals.get("種類", 15) or 0) if vals.get("種類", "") != "" else 15),
                ("use", int(vals.get("用途", 0) or 0) if vals.get("用途", "") != "" else 0),
                ("category", int(vals.get("カテゴリ", 0) or 0) if vals.get("カテゴリ", "") != "" else 0),
                ("rarity", int(vals.get("レア度", 0) or 0) if vals.get("レア度", "") != "" else 0),
            )
        elif def_type == "SID":
            icon_meta = (
                ("disp_icon", str(vals.get("表示アイコン", "") or "")),
                ("state_icon", str(vals.get("状態アイコン", "") or "")),
            )
        elif def_type == "JID":
            icon_meta = (
                ("icon_name", str(vals.get("アイコン名", "") or "")),
                ("sex", int(vals.get("性別", 0) or 0) if vals.get("性別", "") != "" else 0),
            )
        elif def_type == "PID":
            icon_meta = (
                ("face", str(vals.get("顔", "") or "")),
                ("name_key", str(vals.get("名前", "") or "")),
            )
        defs.append(_RawEntityDef(
            entity_id=rkey,
            entity_type=def_type,
            source_layer=source_layer,
            file_rel=file_rel,
            table=tname,
            row_idx=ridx,
            name_key=str(vals.get("名前", "") or ""),
            help_key=str(vals.get("ヘルプ", "") or ""),
            aids=tuple(aids),
            icon_meta=icon_meta,
            lottery_group=str(vals.get("抽選グループ", "") or "") if def_type == "IID" else "",
            forward_tokens=tuple(fwd_tokens),
            msbt_links=tuple(msbt_links),
        ))


def _table_rows_map(bf: gb.BinFile | None, tname: str) -> dict[tuple[str, str], tuple[int, gb.Row]]:
    out: dict[tuple[str, str], tuple[int, gb.Row]] = {}
    if bf is None:
        return out
    tbl = next((t for t in bf.tables if t.name == tname), None)
    if tbl is None:
        return out
    if tbl.kind == 1:
        for idx, r in enumerate(tbl.rows):
            rk = str(r.key) if r.key else f"__IDX_{idx}"
            out[("", rk)] = (idx, r)
    else:
        for g in tbl.groups:
            for idx, r in enumerate(g.rows):
                rk = str(r.key) if r.key else f"__IDX_{idx}"
                out[(g.name, rk)] = (idx, r)
    return out


def _extract_merged_person_fragment(
    ps_cur: gb.BinFile,
    ps_base: gb.BinFile | None,
    ms_cur: gb.BinFile,
    ms_base: gb.BinFile | None,
    source_layer: str,
    sig: Any,
) -> _FileFragment:
    """Read-only 3-way field-level overlay of dirty Person.bin across Person & Map sessions.

    Never mutates either session's BinFile or dirty flags, and never invokes `mod_global_save`.
    When both sessions edit the exact same field to different values, both sides' reference
    tokens are indexed (deduplicated) and a clear conflict diagnostic is recorded.
    """
    defs: list[_RawEntityDef] = []
    refs: list[_RawRefEdge] = []
    msbt_uses: list[_RawMsbtUse] = []
    bf_rows: list[tuple[str, str, str, str]] = []
    templates, appearance_rows = [], []
    glid_pairs: list[tuple[str, str]] = []
    diagnostics: list[str] = []

    table_names: list[str] = []
    seen_tnames: set[str] = set()
    for bf in (ps_cur, ms_cur):
        for tbl in bf.tables:
            if tbl.name not in seen_tnames:
                seen_tnames.add(tbl.name)
                table_names.append(tbl.name)

    for tname in table_names:
        pc_map = _table_rows_map(ps_cur, tname)
        pb_map = _table_rows_map(ps_base, tname)
        mc_map = _table_rows_map(ms_cur, tname)
        mb_map = _table_rows_map(ms_base, tname)

        ordered_keys: list[tuple[str, str]] = []
        seen_keys: set[tuple[str, str]] = set()
        for mp_dict in (pc_map, mc_map):
            for k in mp_dict:
                if k not in seen_keys:
                    seen_keys.add(k)
                    ordered_keys.append(k)

        for key_tuple in ordered_keys:
            gname, rk = key_tuple
            p_entry = pc_map.get(key_tuple)
            pb_entry = pb_map.get(key_tuple)
            m_entry = mc_map.get(key_tuple)
            mb_entry = mb_map.get(key_tuple)

            p_row = p_entry[1] if p_entry is not None else None
            pb_row = pb_entry[1] if pb_entry is not None else None
            m_row = m_entry[1] if m_entry is not None else None
            mb_row = mb_entry[1] if mb_entry is not None else None

            if p_row is not None and m_row is None:
                # Deleted on map side?
                p_changed_row = pb_row is None or any(
                    gb._norm_val(p_row.values.get(fn)) != gb._norm_val(pb_row.values.get(fn))
                    for fn in set(p_row.values.keys()) | set(pb_row.values.keys())
                )
                if mb_row is not None and not p_changed_row:
                    # Clean deletion on map side
                    continue
                if mb_row is not None and p_changed_row:
                    diagnostics.append(
                        f"Person.bin:{tname}.{p_row.key or rk} 在角色与地图编辑器间存在删除/修改冲突（索引已保留角色侧引用）"
                    )
                _extract_row_into(
                    file_rel="Person.bin", tname=tname, gname=gname, ridx=p_entry[0],
                    rkey=str(p_row.key or ""), vals=p_row.values, source_layer=source_layer,
                    is_item_file=False, is_skill_file=False, is_person_file=True,
                    is_job_file=False, is_legion_file=False, is_asset_file=False,
                    is_growth_file=False, is_battlefield=False,
                    defs=defs, refs=refs, msbt_uses=msbt_uses, bf_rows=bf_rows, glid_pairs=glid_pairs, templates=templates, appearance_rows=appearance_rows,
                )
                continue

            if m_row is not None and p_row is None:
                m_changed_row = mb_row is None or any(
                    gb._norm_val(m_row.values.get(fn)) != gb._norm_val(mb_row.values.get(fn))
                    for fn in set(m_row.values.keys()) | set(mb_row.values.keys())
                )
                if pb_row is not None and not m_changed_row:
                    continue
                if pb_row is not None and m_changed_row:
                    diagnostics.append(
                        f"Person.bin:{tname}.{m_row.key or rk} 在角色与地图编辑器间存在删除/修改冲突（索引已保留地图侧引用）"
                    )
                _extract_row_into(
                    file_rel="Person.bin", tname=tname, gname=gname, ridx=m_entry[0],
                    rkey=str(m_row.key or ""), vals=m_row.values, source_layer=source_layer,
                    is_item_file=False, is_skill_file=False, is_person_file=True,
                    is_job_file=False, is_legion_file=False, is_asset_file=False,
                    is_growth_file=False, is_battlefield=False,
                    defs=defs, refs=refs, msbt_uses=msbt_uses, bf_rows=bf_rows, glid_pairs=glid_pairs, templates=templates, appearance_rows=appearance_rows,
                )
                continue

            assert p_row is not None and m_row is not None
            pv = p_row.values
            pbv = pb_row.values if pb_row is not None else {}
            mv = m_row.values
            mbv = mb_row.values if mb_row is not None else {}
            merged_vals: dict[str, Any] = {}
            extra_vals: dict[str, Any] = {}
            all_fields = dict.fromkeys(list(pv.keys()) + list(mv.keys()))
            for fn in all_fields:
                p_val = pv.get(fn)
                m_val = mv.get(fn)
                np = gb._norm_val(p_val)
                nm = gb._norm_val(m_val)
                if np == nm:
                    merged_vals[fn] = p_val
                    continue
                p_changed = (pb_row is None) or (np != gb._norm_val(pbv.get(fn)))
                m_changed = (mb_row is None) or (nm != gb._norm_val(mbv.get(fn)))
                if p_changed and not m_changed:
                    merged_vals[fn] = p_val
                elif m_changed and not p_changed:
                    merged_vals[fn] = m_val
                else:
                    # Same-field conflict (or mismatched baselines): index BOTH sides & emit diagnostic
                    merged_vals[fn] = p_val
                    extra_vals[fn] = m_val
                    p_prev = _format_value_preview(p_val)
                    m_prev = _format_value_preview(m_val)
                    diagnostics.append(
                        f"Person.bin:{tname}.{p_row.key or rk}.{fn} 在角色与地图编辑器中存在同字段冲突"
                        f"（角色={p_prev} / 地图={m_prev}，索引已保留双方引用）"
                    )

            _extract_row_into(
                file_rel="Person.bin", tname=tname, gname=gname, ridx=p_entry[0],
                rkey=str(p_row.key or ""), vals=merged_vals, source_layer=source_layer,
                is_item_file=False, is_skill_file=False, is_person_file=True,
                is_job_file=False, is_legion_file=False, is_asset_file=False,
                is_growth_file=False, is_battlefield=False,
                defs=defs, refs=refs, msbt_uses=msbt_uses, bf_rows=bf_rows, glid_pairs=glid_pairs, templates=templates, appearance_rows=appearance_rows,
                extra_field_vals=extra_vals or None,
            )

    # Deduplicate edges/uses by logical reference identity (ignoring differing preview strings)
    dedup_refs_map: dict[tuple[Any, ...], _RawRefEdge] = {}
    for e in refs:
        lk = (e.file_rel, e.table, e.group, e.row_key, e.row_idx, e.field, e.target_id)
        dedup_refs_map.setdefault(lk, e)
    dedup_uses_map: dict[tuple[Any, ...], _RawMsbtUse] = {}
    for u in msbt_uses:
        lk = (u.file_rel, u.table, u.group, u.row_key, u.row_idx, u.field, u.msbt_key)
        dedup_uses_map.setdefault(lk, u)
    dedup_refs = tuple(dedup_refs_map.values())
    dedup_uses = tuple(dedup_uses_map.values())
    return _FileFragment(
        file_rel="Person.bin",
        source_layer=source_layer,
        sig=sig,
        defs=tuple(defs),
        refs=dedup_refs,
        msbt_uses=dedup_uses,
        battlefield_rows=tuple(bf_rows),
        lottery_group_counts=(),
        glid_pairs=tuple(glid_pairs), templates=tuple(templates), appearance_rows=tuple(appearance_rows),
        diagnostics=tuple(diagnostics),
    )


def _extract_bin_fragment(
    file_rel: str,
    bf: gb.BinFile,
    source_layer: str,
    sig: Any,
) -> _FileFragment:
    defs: list[_RawEntityDef] = []
    refs: list[_RawRefEdge] = []
    msbt_uses: list[_RawMsbtUse] = []
    bf_rows: list[tuple[str, str, str, str]] = []
    lottery_counts: list[tuple[str, int]] = []
    templates, appearance_rows = [], []
    glid_pairs: list[tuple[str, str]] = []

    is_item_file = file_rel in ("Item.bin", "Item_P0.bin", "Item_P1.bin")
    is_skill_file = file_rel in ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin")
    is_person_file = file_rel == "Person.bin"
    is_job_file = file_rel == "Job.bin"
    is_legion_file = file_rel == "Legion.bin"
    is_asset_file = file_rel in ("AssetTable.bin", "AssetTable_P0.bin", "AssetTable_P1.bin")
    is_growth_file = file_rel == "Growth.bin"
    is_battlefield = file_rel == "BattleField.bin"

    for tbl in bf.tables:
        tname = tbl.name
        if is_item_file and tname == "抽選" and tbl.kind == 2:
            for grp in tbl.groups:
                lottery_counts.append((grp.name, len(grp.rows)))

        if tbl.kind == 1:
            row_iter = [("", idx, r) for idx, r in enumerate(tbl.rows)]
        else:
            row_iter = [
                (grp.name, idx, r)
                for grp in tbl.groups
                for idx, r in enumerate(grp.rows)
            ]

        for gname, ridx, row in row_iter:
            _extract_row_into(
                file_rel=file_rel,
                tname=tname,
                gname=gname,
                ridx=ridx,
                rkey=str(row.key or ""),
                vals=row.values,
                source_layer=source_layer,
                is_item_file=is_item_file,
                is_skill_file=is_skill_file,
                is_person_file=is_person_file,
                is_job_file=is_job_file,
                is_legion_file=is_legion_file,
                is_asset_file=is_asset_file,
                is_growth_file=is_growth_file,
                is_battlefield=is_battlefield,
                defs=defs,
                refs=refs,
                msbt_uses=msbt_uses,
                bf_rows=bf_rows,
                glid_pairs=glid_pairs, templates=templates, appearance_rows=appearance_rows,
            )

    return _FileFragment(
        file_rel=file_rel,
        source_layer=source_layer,
        sig=sig,
        defs=tuple(defs),
        refs=tuple(refs),
        msbt_uses=tuple(msbt_uses),
        battlefield_rows=tuple(bf_rows),
        lottery_group_counts=tuple(lottery_counts),
        glid_pairs=tuple(glid_pairs), templates=tuple(templates), appearance_rows=tuple(appearance_rows),
    )


# ---------------------------------------------------------------------------
# Immutable snapshot
# ---------------------------------------------------------------------------

class GlobalRefSnapshot:
    """Thread-safe immutable snapshot produced by `GlobalRefIndexManager`."""

    def __init__(
        self,
        *,
        entities: dict[str, EntityRecord],
        msbt_texts: dict[str, str],
        msbt_sources: dict[str, str],
        msbt_uses: dict[str, tuple[_RawMsbtUse, ...]],
        refs_by_target: dict[str, tuple[_RawRefEdge, ...]],
        defs_by_id: dict[str, _RawEntityDef],
        dispos_stage_map: dict[str, str],
        playable_dispos: frozenset[str],
        glid_to_pid: dict[str, str],
        lottery_group_counts: dict[str, int],
        cn_names: dict[str, dict[str, str]],
        skipped_files: tuple[SkippedFileRecord, ...],
        stats: IndexStats,
        generation: int,
        vanilla_root: Path | None,
        mod_data_root: Path | None,
        diagnostics: tuple[str, ...] = (),
        template_users=None,
    ) -> None:
        self.entities = entities
        self.msbt_texts = msbt_texts
        self.msbt_sources = msbt_sources
        self._msbt_uses = msbt_uses
        self._refs_by_target = refs_by_target
        self._defs_by_id = defs_by_id
        self.dispos_stage_map = dispos_stage_map
        self.playable_dispos = playable_dispos
        self.glid_to_pid = glid_to_pid
        self.template_users = MappingProxyType(template_users or {})
        owners = defaultdict(set)
        growth = {}
        for key, edges in self.template_users.items():
            for edge in edges:
                owners[edge.row_key].add(key)
            if key.kind == "person_growth_list":
                growth[key.template_id] = tuple(dict.fromkeys(e.row_key for e in edges))
        self.glid_to_pids = MappingProxyType(growth)
        self.owner_templates = MappingProxyType({k: frozenset(v) for k, v in owners.items()})
        self._lottery_group_counts = lottery_group_counts
        self._cn_names = cn_names
        self.skipped_files = skipped_files
        self.stats = stats
        self.generation = generation
        self.vanilla_root = vanilla_root
        self.mod_data_root = mod_data_root
        self.diagnostics = diagnostics
        self._sorted_entities: list[EntityRecord] = sorted(
            entities.values(),
            key=lambda e: (ENTITY_TYPES.index(e.entity_type), e.entity_id),
        )
        self._query_cache: dict[str, EntityQueryResult] = {}
        self._search_blob: dict[str, str] = {}
        for rec in self._sorted_entities:
            self._search_blob[rec.entity_id] = (
                f"{rec.entity_id} {rec.name_zh} {rec.name_key} {rec.help_key}"
            ).lower()

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        return self.entities.get(entity_id)

    def resolve_name(self, entity_id: str) -> str:
        rec = self.entities.get(entity_id)
        if rec is not None and rec.name_zh:
            return rec.name_zh
        if entity_id in self.msbt_texts and self.msbt_texts[entity_id]:
            return self.msbt_texts[entity_id]
        h = f"{core.id_hash(entity_id):08x}"
        for cat in ("items", "skills", "units", "classes"):
            nm = self._cn_names.get(cat, {}).get(h)
            if nm:
                return nm
        return entity_id

    def stage_label_for(self, file_rel: str) -> str:
        if file_rel.startswith("Dispos/"):
            stem = Path(file_rel).stem
            return self.dispos_stage_map.get(stem, stem)
        if file_rel.startswith("HubDispos/"):
            return Path(file_rel).stem
        return ""

    def search_entities_with_total(
        self,
        query: str = "",
        entity_type: str = "ALL",
        source_filter: str = "ALL",
        *,
        limit: int = 800,
    ) -> tuple[list[EntityRecord], int]:
        et = (entity_type or "ALL").upper()
        sf = source_filter or "ALL"
        q = (query or "").strip().lower()
        q_parts = [p for p in q.split() if p]
        out: list[EntityRecord] = []
        total = 0
        for rec in self._sorted_entities:
            if et != "ALL" and rec.entity_type != et:
                continue
            if sf == "memory" and rec.source_layer != "memory":
                continue
            if sf == "mod_or_memory" and rec.source_layer == "vanilla":
                continue
            if q_parts:
                blob = self._search_blob[rec.entity_id]
                if not all(part in blob for part in q_parts):
                    continue
            total += 1
            if len(out) < limit:
                out.append(rec)
        return out, total

    def search_entities(
        self,
        query: str = "",
        entity_type: str = "ALL",
        source_filter: str = "ALL",
        *,
        limit: int = 800,
    ) -> list[EntityRecord]:
        rows, _total = self.search_entities_with_total(query, entity_type, source_filter, limit=limit)
        return rows

    def find_msbt_users(self, msbt_key: str) -> tuple[RefHit, ...]:
        """Return every row across all scanned `.bin` files that references `msbt_key`."""
        uses = self._msbt_uses.get(msbt_key, ())
        txt = self.msbt_texts.get(msbt_key, "")
        hits: list[RefHit] = []
        for u in uses:
            lbl_name = self.resolve_name(u.row_key) if u.row_key else u.file_rel
            jt = _make_jump_target(u.file_rel, u.table, u.group, u.row_key, u.row_idx, u.field)
            hits.append(RefHit(
                entity_id=msbt_key,
                direction="shared",
                category="相关文本与图标",
                source_layer=u.source_layer,
                file_rel=u.file_rel,
                table=u.table,
                group=u.group,
                row_key=u.row_key,
                row_idx=u.row_idx,
                field=u.field,
                value_preview=msbt_key,
                label=f"{lbl_name} ({u.row_key}) · {u.field}" if u.row_key else f"{u.file_rel}:{u.table}.{u.field}",
                stage_id=self.stage_label_for(u.file_rel),
                jump_target=jt,
                is_readonly_or_dlc=_is_dlc_or_readonly_file(u.file_rel, u.table, self.playable_dispos),
                msbt_key=msbt_key,
                msbt_text=txt,
            ))
        return tuple(hits)

    def _g0_linked_ids(self, entity_id: str) -> list[tuple[str, str]]:
        """Return `(target_id, relation_label)` for G0 convention naming links."""
        out: list[tuple[str, str]] = []
        if entity_id.startswith("IID_G0_Legion_"):
            lid = entity_id.removeprefix("IID_G0_Legion_")
            if lid:
                out.append((lid, "G0军团契约 → 军团"))
        elif entity_id.startswith(("IID_G0_Recruit_", "IID_G0_Dismiss_")):
            slug = entity_id.split("_", 3)[-1]
            pid = f"PID_G0_Recruit_{slug}"
            out.append((pid, "G0招募/解雇道具 → 角色"))
        elif entity_id.startswith("LID_"):
            iid = f"IID_G0_Legion_{entity_id}"
            if iid in self.entities:
                out.append((iid, "G0军团契约道具"))
        elif entity_id.startswith("PID_G0_Recruit_"):
            slug = entity_id.removeprefix("PID_G0_Recruit_")
            for prefix, lbl in (("IID_G0_Recruit_", "G0招募道具"), ("IID_G0_Dismiss_", "G0解雇道具")):
                iid = f"{prefix}{slug}"
                if iid in self.entities:
                    out.append((iid, lbl))
        return out

    def query_entity(self, entity_id: str) -> EntityQueryResult:
        if not entity_id:
            return EntityQueryResult(None, "", (), (), (), ())
        cached = self._query_cache.get(entity_id)
        if cached is not None:
            return cached

        rec = self.entities.get(entity_id)
        rdef = self._defs_by_id.get(entity_id)
        forward: list[RefHit] = []
        reverse: list[RefHit] = []
        shared: list[RefHit] = []

        # 1. Forward links from entity definition row
        if rdef is not None:
            for fn, tok, preview in rdef.forward_tokens:
                tt = _entity_type_of(tok)
                t_rec = self.entities.get(tok)
                t_name = self.resolve_name(tok)
                jt = (
                    t_rec.jump_target
                    if (t_rec is not None and t_rec.jump_target is not None)
                    else _make_jump_target(rdef.file_rel, rdef.table, "", entity_id, rdef.row_idx, fn)
                )
                cat = _classify_category("forward", rdef.file_rel, rdef.table, fn, target_type=tt)
                forward.append(RefHit(
                    entity_id=entity_id,
                    direction="forward",
                    category=cat,
                    source_layer=rdef.source_layer,
                    file_rel=rdef.file_rel,
                    table=rdef.table,
                    group="",
                    row_key=entity_id,
                    row_idx=rdef.row_idx,
                    field=fn,
                    value_preview=preview,
                    label=f"{fn} → {t_name} ({tok})",
                    stage_id="",
                    jump_target=jt,
                    is_readonly_or_dlc=False,
                ))

            # Lottery group forward link on items
            if rdef.lottery_group:
                cnt = self._lottery_group_counts.get(rdef.lottery_group, 0)
                jt = RefJumpTarget("item_edit", "lottery", "", "Item.bin", "抽選", rdef.lottery_group, "", 0 if cnt else None, "抽選グループ")
                forward.append(RefHit(
                    entity_id=entity_id,
                    direction="forward",
                    category="商店与抽奖",
                    source_layer=rdef.source_layer,
                    file_rel=rdef.file_rel,
                    table=rdef.table,
                    group=rdef.lottery_group,
                    row_key=entity_id,
                    row_idx=rdef.row_idx,
                    field="抽選グループ",
                    value_preview=rdef.lottery_group,
                    label=f"抽選グループ → {rdef.lottery_group} ({cnt} 条)",
                    stage_id="",
                    jump_target=jt,
                    is_readonly_or_dlc=False,
                ))

            # MSBT forward nodes + shared reverse lookup
            seen_msbt_keys: set[str] = set()
            for fn, mkey in rdef.msbt_links:
                mtxt = self.msbt_texts.get(mkey, "")
                mlayer = self.msbt_sources.get(mkey, rdef.source_layer)
                jt = _make_jump_target(rdef.file_rel, rdef.table, "", entity_id, rdef.row_idx, fn)
                short_txt = mtxt.replace("\n", " ")[:60] if mtxt else "（无译文）"
                forward.append(RefHit(
                    entity_id=entity_id,
                    direction="forward",
                    category="相关文本与图标",
                    source_layer=mlayer,
                    file_rel=rdef.file_rel,
                    table=rdef.table,
                    group="",
                    row_key=entity_id,
                    row_idx=rdef.row_idx,
                    field=fn,
                    value_preview=mkey,
                    label=f"{fn} → {mkey}: {short_txt}",
                    stage_id="",
                    jump_target=jt,
                    is_readonly_or_dlc=False,
                    msbt_key=mkey,
                    msbt_text=mtxt,
                ))
                if mkey not in seen_msbt_keys:
                    seen_msbt_keys.add(mkey)
                    for u in self._msbt_uses.get(mkey, ()):
                        if u.file_rel == rdef.file_rel and u.table == rdef.table and u.row_key == entity_id and u.field == fn:
                            continue
                        if u.row_key == entity_id and u.file_rel == rdef.file_rel:
                            continue
                        u_name = self.resolve_name(u.row_key) if u.row_key else u.file_rel
                        u_jt = _make_jump_target(u.file_rel, u.table, u.group, u.row_key, u.row_idx, u.field)
                        shared.append(RefHit(
                            entity_id=entity_id,
                            direction="shared",
                            category="相关文本与图标",
                            source_layer=u.source_layer,
                            file_rel=u.file_rel,
                            table=u.table,
                            group=u.group,
                            row_key=u.row_key,
                            row_idx=u.row_idx,
                            field=u.field,
                            value_preview=mkey,
                            label=f"共享 {mkey} ← {u_name} ({u.row_key}) · {u.field}",
                            stage_id=self.stage_label_for(u.file_rel),
                            jump_target=u_jt,
                            is_readonly_or_dlc=_is_dlc_or_readonly_file(u.file_rel, u.table, self.playable_dispos),
                            msbt_key=mkey,
                            msbt_text=mtxt,
                        ))

            # AID 2-hop links
            for aid in rdef.aids:
                if aid == entity_id:
                    continue
                for edge in self._refs_by_target.get(aid, ()):
                    if not _is_aid_two_hop_file(edge.file_rel):
                        continue
                    jt = _make_jump_target(edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field)
                    row_disp = f"{edge.row_key}" if edge.row_key else f"[{edge.row_idx}]"
                    forward.append(RefHit(
                        entity_id=entity_id,
                        direction="forward",
                        category="外观与资源",
                        source_layer=edge.source_layer,
                        file_rel=edge.file_rel,
                        table=edge.table,
                        group=edge.group,
                        row_key=edge.row_key,
                        row_idx=edge.row_idx,
                        field=edge.field,
                        value_preview=edge.value_preview,
                        label=f"经 {aid} → {edge.file_rel}:{edge.table} {row_disp} · {edge.field}",
                        stage_id=self.stage_label_for(edge.file_rel),
                        jump_target=jt,
                        is_readonly_or_dlc=_is_dlc_or_readonly_file(edge.file_rel, edge.table, self.playable_dispos),
                        via_aid=aid,
                    ))

        # 2. G0 convention naming links
        for g_tid, g_lbl in self._g0_linked_ids(entity_id):
            t_rec = self.entities.get(g_tid)
            t_name = self.resolve_name(g_tid)
            is_fwd = entity_id.startswith("IID_G0_")
            jt = (
                t_rec.jump_target
                if (t_rec is not None and t_rec.jump_target is not None)
                else RefJumpTarget("browse", "", g_tid, "", "", "", g_tid)
            )
            hit = RefHit(
                entity_id=entity_id,
                direction="forward" if is_fwd else "reverse",
                category="兵种与军团" if g_tid.startswith("LID_") or entity_id.startswith("LID_") else "角色使用",
                source_layer=t_rec.source_layer if t_rec else (rec.source_layer if rec else "vanilla"),
                file_rel=t_rec.file_rel if t_rec else "",
                table=t_rec.table if t_rec else "",
                group="",
                row_key=g_tid,
                row_idx=t_rec.row_idx if t_rec else None,
                field="G0命名约定",
                value_preview=g_tid,
                label=f"{g_lbl}: {t_name} ({g_tid})",
                stage_id="",
                jump_target=jt,
                is_readonly_or_dlc=False,
            )
            if is_fwd:
                forward.append(hit)
            else:
                reverse.append(hit)

        # 3. Direct reverse edges across all scanned .bin files
        for edge in self._refs_by_target.get(entity_id, ()):
            stage_id = self.stage_label_for(edge.file_rel)
            jt = _make_jump_target(edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field)
            cat = _classify_category("reverse", edge.file_rel, edge.table, edge.field)
            if edge.row_key:
                owner_name = self.resolve_name(edge.row_key)
                if owner_name != edge.row_key:
                    owner_txt = f"{owner_name} ({edge.row_key})"
                else:
                    owner_txt = edge.row_key
            elif edge.group:
                owner_txt = f"{edge.group}[{edge.row_idx}]"
            else:
                owner_txt = f"[{edge.row_idx}]"
            extra = " (无前缀token)" if edge.unprefixed_growth else ""
            if stage_id and edge.file_rel.startswith("Dispos/"):
                lbl = f"{stage_id} · {owner_txt} · {edge.field}"
            else:
                lbl = f"{edge.file_rel}:{edge.table} · {owner_txt} · {edge.field}{extra}"
            reverse.append(RefHit(
                entity_id=entity_id,
                direction="reverse",
                category=cat,
                source_layer=edge.source_layer,
                file_rel=edge.file_rel,
                table=edge.table,
                group=edge.group,
                row_key=edge.row_key,
                row_idx=edge.row_idx,
                field=edge.field,
                value_preview=edge.value_preview,
                label=lbl,
                stage_id=stage_id,
                jump_target=jt,
                is_readonly_or_dlc=_is_dlc_or_readonly_file(edge.file_rel, edge.table, self.playable_dispos),
            ))

        all_hits = tuple(forward + reverse + shared)
        result = EntityQueryResult(
            entity=rec,
            entity_id=entity_id,
            forward=tuple(forward),
            reverse=tuple(reverse),
            shared=tuple(shared),
            all_hits=all_hits,
        )
        self._query_cache[entity_id] = result
        return result


# ---------------------------------------------------------------------------
# Index manager (caching, incremental refresh, async build with cancellation)
# ---------------------------------------------------------------------------

class GlobalRefIndexManager:
    """Manages incremental fragment caching, 3-layer overlay, and background builds."""

    def __init__(
        self,
        vanilla_root: Path | None = None,
        mod_dir: Path | None = None,
        *,
        session_provider: Callable[[], LoadedSessionsSnapshot] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._session_provider = session_provider
        self._vanilla_root: Path | None = None
        self._van_gd: Path | None = None
        self._van_base: Path | None = None
        self._mod_input_dir: Path | None = None
        self._mod_data_root: Path | None = None
        self._mod_gd: Path | None = None

        self._fragments: dict[str, _FileFragment] = {}
        self._msbt_cache: dict[str, tuple[Any, dict[str, str], str, str]] = {}
        self._live_fp_cache: dict[tuple[str, int], tuple[Any, Any]] = {}
        self._appearance_tpl_cache: list[Any] = [None, {}]
        self._cn_names: dict[str, dict[str, str]] | None = None
        self._snapshot: GlobalRefSnapshot | None = None
        self._build_gen: int = 0
        self._active_cancel: threading.Event | None = None

        # Observability counters for tests & diagnostics
        self.file_parse_count: int = 0
        self.msbt_parse_count: int = 0

        self.set_roots(vanilla_root, mod_dir)

    @property
    def snapshot(self) -> GlobalRefSnapshot | None:
        with self._lock:
            return self._snapshot

    @property
    def build_generation(self) -> int:
        with self._lock:
            return self._build_gen

    def set_roots(self, vanilla_root: Path | None, mod_dir: Path | None) -> bool:
        van_raw = Path(vanilla_root) if vanilla_root is not None else None
        van_gd = mp._find_vanilla_gamedata(van_raw) if van_raw is not None else None
        van_base = (van_gd.parent if van_gd.name == "GameData" else van_raw) if van_gd is not None else None
        mod_in = Path(mod_dir) if mod_dir is not None else None
        mod_data = mp.resolve_mod_data_root(mod_in) if mod_in is not None else None
        mod_gd = mp.resolve_mod_gamedata_dir(mod_in) if mod_in is not None else None

        with self._lock:
            changed = (
                van_gd != self._van_gd
                or mod_gd != self._mod_gd
                or mod_data != self._mod_data_root
            )
            self._vanilla_root = van_raw
            self._van_gd = van_gd
            self._van_base = van_base
            self._mod_input_dir = mod_in
            self._mod_data_root = mod_data
            self._mod_gd = mod_gd
            if changed:
                self.invalidate()
            return changed

    def invalidate(self) -> None:
        with self._lock:
            self._build_gen += 1
            if self._active_cancel is not None:
                self._active_cancel.set()
                self._active_cancel = None
            self._fragments.clear()
            self._msbt_cache.clear()
            self._live_fp_cache.clear()
            self._appearance_tpl_cache = [None, {}]
            self._snapshot = None

    def cancel_active_build(self) -> None:
        with self._lock:
            self._build_gen += 1
            if self._active_cancel is not None:
                self._active_cancel.set()
                self._active_cancel = None

    def _load_cn_names(self) -> dict[str, dict[str, str]]:
        if self._cn_names is not None:
            return self._cn_names
        data: dict[str, dict[str, str]] = {}
        for base in (self._van_base, HERE):
            if base is None:
                continue
            p = base / "chinese_names.json"
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    break
                except Exception:
                    pass
        self._cn_names = data
        return data

    def _cached_bin_fp(self, rel: str, bf: gb.BinFile, rev_key: Any) -> Any:
        ck = (rel, id(bf))
        with self._lock:
            prev = self._live_fp_cache.get(ck)
        if prev is not None and prev[0] == rev_key:
            return prev[1]
        fp = _bin_content_fingerprint(bf)
        with self._lock:
            self._live_fp_cache[ck] = (rev_key, fp)
        return fp

    def _cached_msbt_fp(self, fname: str, doc: Any, rev_key: Any) -> int:
        ck = (f"msbt:{fname}", id(doc))
        with self._lock:
            prev = self._live_fp_cache.get(ck)
        if prev is not None and prev[0] == rev_key:
            return prev[1]
        fp = _msbt_doc_fingerprint(doc)
        with self._lock:
            self._live_fp_cache[ck] = (rev_key, fp)
        return fp

    def _collect_live_sources(
        self,
        sessions: LoadedSessionsSnapshot,
    ) -> tuple[dict[str, tuple[Any, str, Any]], dict[str, tuple[Any, str, Any]]]:
        """Collect already-loaded in-memory `.bin` and MSBT sources (calling thread only)."""
        live_bins: dict[str, tuple[Any, str, Any]] = {}
        live_msbts: dict[str, tuple[Any, str, Any]] = {}
        mod_gd = self._mod_gd

        def _non_dirty_layer(rel: str) -> str:
            if mod_gd is not None and (mod_gd / rel).is_file():
                return "mod"
            return "vanilla"

        def _disk_sig(rel: str) -> Any:
            return _file_stat_sig(mod_gd / rel) if mod_gd is not None else None

        iss = sessions.item_skill_session
        if iss is not None:
            rev = int(getattr(iss, "_session_rev", 0))
            file_revs = getattr(iss, "_file_revs", None)
            has_file_revs = isinstance(file_revs, dict)
            for rel, bf, dirty_attr in (
                ("Item.bin", getattr(iss, "cur_bf", None), "_item_dirty"),
                ("Legion.bin", getattr(iss, "cur_legion_bf", None), "_legion_dirty"),
                ("Skill.bin", getattr(iss, "cur_skill_bf", None), "_skill_dirty"),
            ):
                if bf is None:
                    continue
                is_dirty = bool(getattr(iss, dirty_attr, False))
                layer = "memory" if is_dirty else _non_dirty_layer(rel)
                if is_dirty:
                    if has_file_revs:
                        frev = ("frev", int(file_revs.get(rel, 0)))
                    else:
                        frev = ("fp", self._cached_bin_fp(rel, bf, rev))
                else:
                    frev = 0
                sig = ("mem", rel, id(bf), is_dirty, frev, _disk_sig(rel))
                live_bins[rel] = (bf, layer, sig)
            for fname, doc_attr, dirty_attr in (
                ("Item.msbt.zst", "item_msg_doc", "_msg_dirty"),
                ("Skill.msbt.zst", "skill_msg_doc", "_skill_msg_dirty"),
            ):
                doc = getattr(iss, doc_attr, None)
                if doc is None:
                    continue
                is_dirty = bool(getattr(iss, dirty_attr, False))
                if is_dirty:
                    if has_file_revs:
                        mrev = ("frev", int(file_revs.get(fname, 0)))
                    else:
                        mrev = ("fp", self._cached_msbt_fp(fname, doc, rev))
                    live_msbts[fname] = (doc, "memory", ("mem_msbt", fname, id(doc), mrev, True))

        js = sessions.job_session
        if js is not None:
            bf = getattr(js, "cur_job", None)
            j_rev = int(getattr(js, "_session_rev", 0))
            j_eseq = int(getattr(js, "_edit_seq", 0))
            j_dirty_bin = bool(getattr(js, "dirty_bin", False))
            j_dirty_msg = bool(getattr(js, "dirty_msg", False))
            if bf is not None:
                layer = "memory" if j_dirty_bin else _non_dirty_layer("Job.bin")
                if j_dirty_bin:
                    j_sig_tok: Any = ("fp", self._cached_bin_fp("Job.bin", bf, (j_rev, j_eseq)))
                else:
                    j_sig_tok = (0, 0)
                sig = ("mem", "Job.bin", id(bf), j_dirty_bin, j_sig_tok, _disk_sig("Job.bin"))
                live_bins["Job.bin"] = (bf, layer, sig)
            if j_dirty_msg:
                doc = getattr(js, "cur_msg_doc", None)
                if doc is not None:
                    m_tok: Any = ("fp", self._cached_msbt_fp("Job.msbt.zst", doc, (j_rev, j_eseq)))
                    live_msbts["Job.msbt.zst"] = (
                        doc,
                        "memory",
                        ("mem_msbt", "Job.msbt.zst", id(doc), m_tok, True),
                    )

        ps = sessions.person_session
        ps_person_dirty = False
        ps_person_cur: gb.BinFile | None = None
        ps_person_base: gb.BinFile | None = None
        ps_person_sig: Any = None
        if ps is not None:
            rev = int(getattr(ps, "_session_rev", 0))
            eseq = int(getattr(ps, "_edit_seq", 0))
            cur_bins = getattr(ps, "cur_bins", None) or {}
            base_bins = getattr(ps, "base_bins", None) or {}
            dirty_bins = getattr(ps, "dirty_bins", None) or {}
            dirty_msgs = getattr(ps, "dirty_msgs", None) or {}
            msg_docs = getattr(ps, "msg_docs", None) or {}
            bin_specs = getattr(ps, "_bin_specs", None) or {
                "person": "Person.bin",
                "growth": "Growth.bin",
                "asset": "AssetTable.bin",
                "profile": "Profile.bin",
                "reliance": "Reliance.bin",
                "costume": "Costume.bin",
            }
            for slot, rel in bin_specs.items():
                bf = cur_bins.get(slot)
                if bf is None:
                    continue
                is_dirty = bool(dirty_bins.get(slot, False))
                layer = "memory" if is_dirty else _non_dirty_layer(rel)
                if is_dirty:
                    sig_tok: Any = ("fp", self._cached_bin_fp(rel, bf, (rev, eseq)))
                else:
                    sig_tok = (0, 0)
                sig = ("mem", rel, id(bf), is_dirty, sig_tok, _disk_sig(rel))
                live_bins[rel] = (bf, layer, sig)
                if rel == "Person.bin":
                    ps_person_dirty = is_dirty
                    ps_person_cur = bf
                    ps_person_base = base_bins.get(slot)
                    ps_person_sig = sig
            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                if dirty_msgs.get(mkey) and msg_docs.get(mkey) is not None:
                    doc = msg_docs[mkey]
                    m_tok: Any = ("fp", self._cached_msbt_fp(fname, doc, (rev, eseq)))
                    live_msbts[fname] = (doc, "memory", ("mem_msbt", fname, id(doc), m_tok))

        ms = sessions.map_session
        if ms is not None:
            eseq = int(getattr(ms, "_edit_seq", 0))
            bin_revs = getattr(ms, "_bin_revs", None)
            has_bin_revs = isinstance(bin_revs, dict)
            cur_bins = getattr(ms, "_cur_bins", None) or {}
            base_bins = getattr(ms, "_base_bins", None) or {}
            dirty_bins = getattr(ms, "_dirty_bins", None) or set()
            for rel, bf in cur_bins.items():
                if bf is None:
                    continue
                is_dirty = rel in dirty_bins
                if is_dirty:
                    if has_bin_revs and rel in bin_revs:
                        ms_tok = ("brev", int(bin_revs[rel]))
                    elif has_bin_revs and len(dirty_bins) >= 2:
                        ms_tok = ("fp", self._cached_bin_fp(f"map:{rel}", bf, eseq))
                    else:
                        ms_tok = ("eseq", eseq)
                else:
                    ms_tok = 0
                sig = ("mem", rel, id(bf), is_dirty, ms_tok, _disk_sig(rel))
                if rel == "Person.bin" and rel in live_bins:
                    if is_dirty and ps_person_dirty and ps_person_cur is not None:
                        dual_sig = ("mem_dual", "Person.bin", ps_person_sig, sig)
                        live_bins[rel] = (
                            ("dual_person", ps_person_cur, ps_person_base, bf, base_bins.get(rel)),
                            "memory",
                            dual_sig,
                        )
                        continue
                    if not (is_dirty and not ps_person_dirty):
                        continue
                layer = "memory" if is_dirty else _non_dirty_layer(rel)
                live_bins[rel] = (bf, layer, sig)

        return live_bins, live_msbts

    def _resolve_msbt_disk_path(self, fname: str) -> tuple[Path | None, str]:
        if self._mod_data_root is not None:
            mod_p = _find_msg_file(self._mod_data_root, fname)
            if mod_p is not None and mod_p.is_file():
                return mod_p, "mod"
        if self._van_base is not None:
            msg_dir = mp._find_vanilla_msg_dir(self._van_base, "CNzh")
            if msg_dir is not None and (msg_dir / fname).is_file():
                return msg_dir / fname, "vanilla"
        fallback = HERE / "CNzh" / fname
        if fallback.is_file():
            return fallback, "vanilla"
        return None, "vanilla"

    def _discover_disk_bins(self) -> dict[str, tuple[Path, str]]:
        files: dict[str, tuple[Path, str]] = {}
        if self._van_gd is not None and self._van_gd.is_dir():
            for p in sorted(self._van_gd.rglob("*.bin")):
                if _is_ignored_bin_path(p):
                    continue
                rel = p.relative_to(self._van_gd).as_posix()
                files[rel] = (p, "vanilla")
        if self._mod_gd is not None and self._mod_gd.is_dir():
            for p in sorted(self._mod_gd.rglob("*.bin")):
                if _is_ignored_bin_path(p):
                    continue
                rel = p.relative_to(self._mod_gd).as_posix()
                files[rel] = (p, "mod")
        return files

    def _build_internal(
        self,
        *,
        force_full: bool,
        gen: int,
        cancel_event: threading.Event | None,
        on_progress: Callable[[int, int, str], None] | None,
        pre_live_frags: dict[str, _FileFragment],
        pre_live_msbts: dict[str, tuple[Any, dict[str, str], str]],
    ) -> GlobalRefSnapshot | None:
        t0 = time.perf_counter()
        with self._lock:
            van_root = self._vanilla_root
            mod_data_root = self._mod_data_root
            prior_frags = {} if force_full else dict(self._fragments)
            prior_msbts = {} if force_full else dict(self._msbt_cache)
            is_incremental = bool(prior_frags) and not force_full
            cn_names = self._load_cn_names()

        disk_bins = self._discover_disk_bins()
        all_rels = sorted(set(disk_bins.keys()) | set(pre_live_frags.keys()))
        total = len(all_rels)
        new_frags: dict[str, _FileFragment] = {}
        refreshed_rels: list[str] = []
        skipped: list[SkippedFileRecord] = []
        parsed_count = 0

        for idx, rel in enumerate(all_rels):
            if cancel_event is not None and cancel_event.is_set():
                return None
            if rel in pre_live_frags:
                frag = pre_live_frags[rel]
                prev = prior_frags.get(rel)
                new_frags[rel] = frag
                if prev is None or prev.sig != frag.sig:
                    refreshed_rels.append(rel)
                if frag.error:
                    skipped.append(SkippedFileRecord(rel, frag.source_layer, frag.error))
                else:
                    parsed_count += 1
                continue

            path, layer = disk_bins[rel]
            if rel in KNOWN_NON_TABLE_BINS:
                skipped.append(SkippedFileRecord(rel, layer, "已知非表文件"))
                continue
            fsig = _file_stat_sig(path)
            sig = (layer, *fsig) if fsig is not None else (layer, str(path), 0, 0, 0, 0, 0, b"")
            prev = prior_frags.get(rel)
            if prev is not None and prev.sig == sig:
                new_frags[rel] = prev
                if prev.error:
                    skipped.append(SkippedFileRecord(rel, prev.source_layer, prev.error))
                else:
                    parsed_count += 1
                continue

            if on_progress is not None and (idx == 0 or idx % 20 == 0 or idx == total - 1):
                on_progress(idx + 1, total, rel)

            try:
                bf = gb.read_bin(path)
                frag = _extract_bin_fragment(rel, bf, layer, sig)
                self.file_parse_count += 1
                parsed_count += 1
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                frag = _FileFragment(
                    file_rel=rel,
                    source_layer=layer,
                    sig=sig,
                    defs=(),
                    refs=(),
                    msbt_uses=(),
                    error=err_msg,
                )
                skipped.append(SkippedFileRecord(rel, layer, err_msg))
                self.file_parse_count += 1

            new_frags[rel] = frag
            refreshed_rels.append(rel)

        # MSBTs (live dirty memory > Mod disk > Vanilla disk)
        new_msbt_cache: dict[str, tuple[Any, dict[str, str], str, str]] = {}
        msbt_texts: dict[str, str] = {}
        msbt_sources: dict[str, str] = {}
        msbt_count = 0
        for fname in CORE_MSBT_NAMES:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if fname in pre_live_msbts:
                msig, texts, layer = pre_live_msbts[fname]
                new_msbt_cache[fname] = (msig, texts, layer, "")
                msbt_texts.update(texts)
                for k in texts:
                    msbt_sources[k] = layer
                msbt_count += 1
                continue

            mp_file, layer = self._resolve_msbt_disk_path(fname)
            if mp_file is None:
                continue
            sig = (layer, _file_stat_sig(mp_file))
            prev_m = prior_msbts.get(fname)
            if prev_m is not None and prev_m[0] == sig:
                texts = prev_m[1]
                err = prev_m[3]
                new_msbt_cache[fname] = prev_m
                if err:
                    skipped.append(SkippedFileRecord(f"Msg/CNzh/{fname}", layer, err))
                else:
                    msbt_texts.update(texts)
                    for k in texts:
                        msbt_sources[k] = layer
                    msbt_count += 1
                continue
            try:
                texts = msbt.read(str(mp_file))
                self.msbt_parse_count += 1
                new_msbt_cache[fname] = (sig, texts, layer, "")
                msbt_texts.update(texts)
                for k in texts:
                    msbt_sources[k] = layer
                msbt_count += 1
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                new_msbt_cache[fname] = (sig, {}, layer, err)
                skipped.append(SkippedFileRecord(f"Msg/CNzh/{fname}", layer, err))

        if cancel_event is not None and cancel_event.is_set():
            return None

        # Merge fragments -> entities, reverse edges, MSBT usages, stage map
        defs_by_id: dict[str, _RawEntityDef] = {}
        refs_by_target_mut: dict[str, list[_RawRefEdge]] = defaultdict(list)
        msbt_uses_mut: dict[str, list[_RawMsbtUse]] = defaultdict(list)
        dispos_stage_map: dict[str, str] = {}
        playable_dispos_mut: set[str] = set()
        glid_to_pid: dict[str, str] = {}
        lottery_group_counts: dict[str, int] = {}
        all_diagnostics: list[str] = []

        # Process base files first so Item.bin overrides DLC when keys overlap
        def _frag_priority(rel: str) -> tuple[int, str]:
            if rel in ("Item.bin", "Skill.bin", "Job.bin", "Person.bin", "Legion.bin", "AssetTable.bin"):
                return (0, rel)
            return (1, rel)

        for rel in sorted(new_frags.keys(), key=_frag_priority):
            frag = new_frags[rel]
            if frag.diagnostics:
                all_diagnostics.extend(frag.diagnostics)
            if frag.error:
                continue
            for rdef in frag.defs:
                if rdef.entity_id not in defs_by_id:
                    defs_by_id[rdef.entity_id] = rdef
            for edge in frag.refs:
                refs_by_target_mut[edge.target_id].append(edge)
            for use in frag.msbt_uses:
                msbt_uses_mut[use.msbt_key].append(use)
            for gname, cnt in frag.lottery_group_counts:
                lottery_group_counts[gname] = cnt
            for st_id, tkey, disp, disp_open in frag.battlefield_rows:
                title = msbt_texts.get(tkey, "") or st_id
                if disp:
                    dispos_stage_map.setdefault(disp, f"{st_id} {title}")
                    playable_dispos_mut.add(disp)
                if disp_open:
                    dispos_stage_map.setdefault(disp_open, f"{st_id} {title}（开示预览）")
            for glid_val, pid_val in frag.glid_pairs:
                glid_to_pid.setdefault(glid_val, pid_val)

        entities: dict[str, EntityRecord] = {}
        for eid, rdef in defs_by_id.items():
            zh = msbt_texts.get(rdef.name_key, "") if rdef.name_key else ""
            if not zh:
                h = f"{core.id_hash(eid):08x}"
                cat_map = {"IID": "items", "SID": "skills", "PID": "units", "JID": "classes"}
                if rdef.entity_type in cat_map:
                    zh = cn_names.get(cat_map[rdef.entity_type], {}).get(h, "")
            if not zh:
                zh = eid.split("_", 1)[1] if "_" in eid else eid
            hprev = msbt_texts.get(rdef.help_key, "") if rdef.help_key else ""
            jt = _make_jump_target(rdef.file_rel, rdef.table, "", eid, rdef.row_idx, "")
            entities[eid] = EntityRecord(
                entity_id=eid,
                entity_type=rdef.entity_type,
                name_zh=zh,
                source_layer=rdef.source_layer,
                file_rel=rdef.file_rel,
                table=rdef.table,
                row_idx=rdef.row_idx,
                name_key=rdef.name_key,
                help_key=rdef.help_key,
                help_preview=hprev.replace("\n", " ")[:120],
                aids=rdef.aids,
                icon_meta=rdef.icon_meta,
                jump_target=jt,
            )

        # Add AID_ tokens referenced in values even when not a row key in アセット情報
        for tid, edges in refs_by_target_mut.items():
            if tid.startswith("AID_") and tid not in entities and not _is_sentinel(tid):
                first = edges[0]
                jt = _make_jump_target(first.file_rel, first.table, first.group, first.row_key, first.row_idx, first.field)
                entities[tid] = EntityRecord(
                    entity_id=tid,
                    entity_type="AID",
                    name_zh=tid.removeprefix("AID_"),
                    source_layer=first.source_layer,
                    file_rel=first.file_rel,
                    table=first.table,
                    row_idx=first.row_idx,
                    jump_target=jt,
                )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        stats = IndexStats(
            total_files_scanned=len(all_rels),
            parsed_bin_count=parsed_count,
            msbt_count=msbt_count,
            skipped_count=len(skipped),
            entity_count=len(entities),
            last_build_ms=elapsed_ms if not is_incremental else (self._snapshot.stats.last_build_ms if self._snapshot else elapsed_ms),
            last_refresh_ms=elapsed_ms,
            last_refresh_files=tuple(refreshed_rels),
            build_mode="incremental" if is_incremental else "full",
        )

        snapshot = GlobalRefSnapshot(
            entities=entities,
            msbt_texts=msbt_texts,
            msbt_sources=msbt_sources,
            msbt_uses={k: tuple(v) for k, v in msbt_uses_mut.items()},
            refs_by_target={k: tuple(v) for k, v in refs_by_target_mut.items()},
            defs_by_id=defs_by_id,
            dispos_stage_map=dispos_stage_map,
            playable_dispos=frozenset(playable_dispos_mut),
            glid_to_pid=glid_to_pid,
            lottery_group_counts=lottery_group_counts,
            cn_names=cn_names,
            skipped_files=tuple(skipped),
            stats=stats,
            generation=gen,
            vanilla_root=van_root,
            mod_data_root=mod_data_root,
            diagnostics=tuple(all_diagnostics),
            template_users=_aggregate_templates(new_frags, appearance_cache=self._appearance_tpl_cache),
        )

        with self._lock:
            if gen != self._build_gen or (cancel_event is not None and cancel_event.is_set()):
                return None
            self._fragments = new_frags
            self._msbt_cache = new_msbt_cache
            self._snapshot = snapshot
            return snapshot

    def _prepare_live_inputs(
        self,
        sessions: LoadedSessionsSnapshot | None,
        *,
        force_full: bool,
    ) -> tuple[dict[str, _FileFragment], dict[str, tuple[Any, dict[str, str], str]]]:
        if sessions is None and self._session_provider is not None:
            sessions = self._session_provider()
        if sessions is None:
            return {}, {}
        live_bins, live_msbts = self._collect_live_sources(sessions)
        with self._lock:
            prior_frags = {} if force_full else self._fragments
            prior_msbts = {} if force_full else self._msbt_cache

        pre_frags: dict[str, _FileFragment] = {}
        for rel, (bf, layer, sig) in live_bins.items():
            prev = prior_frags.get(rel)
            if layer != "memory" and getattr(self, "_guard_disk_overlay", False):
                continue
            if prev is not None and prev.sig == sig and prev.source_layer == layer:
                pre_frags[rel] = prev
            else:
                try:
                    if isinstance(bf, tuple) and len(bf) == 5 and bf[0] == "dual_person":
                        _, ps_cur, ps_base, ms_cur, ms_base = bf
                        frag = _extract_merged_person_fragment(ps_cur, ps_base, ms_cur, ms_base, layer, sig)
                    else:
                        frag = _extract_bin_fragment(rel, bf, layer, sig)
                except Exception as exc:
                    err_msg = f"{type(exc).__name__}: {exc}"
                    frag = _FileFragment(
                        file_rel=rel,
                        source_layer=layer,
                        sig=sig,
                        defs=(),
                        refs=(),
                        msbt_uses=(),
                        error=err_msg,
                    )
                self.file_parse_count += 1
                pre_frags[rel] = frag

        pre_msbts: dict[str, tuple[Any, dict[str, str], str]] = {}
        for fname, (doc, layer, sig) in live_msbts.items():
            prev_m = prior_msbts.get(fname)
            if prev_m is not None and prev_m[0] == sig and prev_m[2] == layer:
                pre_msbts[fname] = (sig, prev_m[1], layer)
            else:
                try:
                    texts = doc.get_texts(preserve_args=False)
                except Exception:
                    texts = {}
                self.msbt_parse_count += 1
                pre_msbts[fname] = (sig, texts, layer)

        return pre_frags, pre_msbts

    def build(
        self,
        *,
        force_full: bool = False,
        sessions: LoadedSessionsSnapshot | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> GlobalRefSnapshot:
        """Synchronously build or incrementally refresh the reference index."""
        with self._lock:
            if self._active_cancel is not None:
                self._active_cancel.set()
                self._active_cancel = None
            self._build_gen += 1
            gen = self._build_gen
        pre_frags, pre_msbts = self._prepare_live_inputs(sessions, force_full=force_full)
        snap = self._build_internal(
            force_full=force_full,
            gen=gen,
            cancel_event=None,
            on_progress=on_progress,
            pre_live_frags=pre_frags,
            pre_live_msbts=pre_msbts,
        )
        assert snap is not None
        return snap

    def refresh(
        self,
        *,
        sessions: LoadedSessionsSnapshot | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> GlobalRefSnapshot:
        """Incrementally refresh changed files / live sessions."""
        return self.build(force_full=False, sessions=sessions, on_progress=on_progress)

    def start_async_build(
        self,
        on_done: Callable[[GlobalRefSnapshot | None, int, BaseException | None], None],
        on_progress: Callable[[int, int, str, int], None] | None = None,
        *,
        force_full: bool = False,
        sessions: LoadedSessionsSnapshot | None = None,
    ) -> int:
        """Start a cancellable background build; returns the monotonic generation ID."""
        cancel_ev = threading.Event()
        with self._lock:
            if self._active_cancel is not None:
                self._active_cancel.set()
            self._active_cancel = cancel_ev
            self._build_gen += 1
            gen = self._build_gen

        # Extract live in-memory fragments on the calling thread so worker never touches Tk sessions
        pre_frags, pre_msbts = self._prepare_live_inputs(sessions, force_full=force_full)

        def _worker() -> None:
            try:
                prog_cb = (
                    (lambda done, tot, rel: on_progress(done, tot, rel, gen))
                    if on_progress is not None
                    else None
                )
                snap = self._build_internal(
                    force_full=force_full,
                    gen=gen,
                    cancel_event=cancel_ev,
                    on_progress=prog_cb,
                    pre_live_frags=pre_frags,
                    pre_live_msbts=pre_msbts,
                )
                on_done(snap, gen, None)
            except BaseException as exc:
                on_done(None, gen, exc)

        t = threading.Thread(target=_worker, name=f"fefw-ref-index-{gen}", daemon=True)
        t.start()
        return gen
