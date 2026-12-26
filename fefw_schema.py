"""Pure stdlib single source of truth for static FEFW cross-table reference schemas.

Zero UI imports, zero file I/O, and zero project-internal module imports.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Collection, Literal, Mapping

ValueKind = Literal["scalar", "list1d", "list2d", "growth_token"]
EvidenceLevel = Literal["confirmed", "inferred"]


@dataclass(frozen=True)
class FieldTypeSpec:
    name: str
    value_kind: ValueKind


@dataclass(frozen=True)
class FieldRefGroupSpec:
    files: tuple[str, ...]
    table: str
    fields: tuple[FieldTypeSpec, ...]
    target_kind: str
    evidence: EvidenceLevel = "confirmed"
    ignore_self_key: bool = False


@dataclass(frozen=True)
class FieldRefSpec:
    file: str
    table: str
    field: str
    target_kind: str
    value_kind: ValueKind
    evidence: EvidenceLevel = "confirmed"
    ignore_self_key: bool = False


# ---------------------------------------------------------------------------
# Entity, catalog, MSBT, and non-table binary constants
# ---------------------------------------------------------------------------

ENTITY_TYPES: tuple[str, ...] = ("IID", "SID", "PID", "JID", "LID", "AID")
ENTITY_PREFIXES: tuple[str, ...] = tuple(f"{t}_" for t in ENTITY_TYPES)
ENTITY_TYPE_LABELS: Mapping[str, str] = MappingProxyType({
    "ALL": "全部",
    "IID": "道具",
    "SID": "特技",
    "PID": "角色",
    "JID": "兵种",
    "LID": "军团",
    "AID": "外观",
})

ENTITY_DEF_LOCS: Mapping[str, tuple[str, str]] = MappingProxyType({
    "IID": ("Item.bin", "アイテム"),
    "SID": ("Skill.bin", "スキル"),
    "PID": ("Person.bin", "個人"),
    "JID": ("Job.bin", "兵種"),
    "LID": ("Legion.bin", "軍団兵"),
})

DEF_CATALOG_FILES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "SID": ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
    "IID": ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
    "PID": ("Person.bin",),
    "JID": ("Job.bin",),
    "RID": ("Job.bin",),
    "LID": ("Legion.bin",),
    "REL_RID": ("Reliance.bin",),
    "SUPPORT": ("Job.bin",),
})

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

KNOWN_NON_TABLE_BINS: frozenset[str] = frozenset({"Gmap/Data.bin"})

# ---------------------------------------------------------------------------
# Sentinel sets
# ---------------------------------------------------------------------------

SKILL_SENTINELS: frozenset[str] = frozenset({"", "SID_無し"})
JOB_SENTINELS: frozenset[str] = frozenset({"", "JID_無し"})
ITEM_SENTINELS: frozenset[str] = frozenset({"", "IID_無し"})
PERSON_SENTINELS: frozenset[str] = frozenset({"", "PID_無し"})
RIDE_SENTINELS: frozenset[str] = frozenset({"", "RID_無し"})
LEGION_SENTINELS: frozenset[str] = frozenset({"", "LID_無し"})

SENTINELS_BY_KIND: Mapping[str, frozenset[str]] = MappingProxyType({
    "SID": SKILL_SENTINELS,
    "JID": JOB_SENTINELS,
    "IID": ITEM_SENTINELS,
    "PID": PERSON_SENTINELS,
    "RID": RIDE_SENTINELS,
    "LID": LEGION_SENTINELS,
    "REL_RID": RIDE_SENTINELS,
})

REF_INDEX_SENTINELS: frozenset[str] = frozenset({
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

# ---------------------------------------------------------------------------
# Shared field-name constants
# ---------------------------------------------------------------------------

JOB_REF_FIELDS: tuple[str, str, str] = ("下級職", "上級職", "下馬先")
JOB_SKILL_ARRAY_FIELD_NAMES: tuple[str, ...] = (
    "所持スキル",
    "味方スキル",
    "敵軍スキル",
    "味方猛撃スキル",
    "敵軍猛撃スキル",
    "戦技スキル",
    "属性スキル",
    "マスタースキル",
)
JOB_RIDE_SKILL_ARRAY_FIELD_NAMES: tuple[str, ...] = (
    "騎乗スキル1段階",
    "騎乗スキル2段階",
)

DISPOS_ITEM_SLOTS: tuple[tuple[str, str], ...] = (
    ("アイテム１", "落下１"),
    ("アイテム２", "落下２"),
    ("アイテム３", "落下３"),
    ("アイテム４", "落下４"),
    ("アイテム５", "落下５"),
)

GROWTH_LIST_LEVELS: tuple[str, ...] = tuple(str(i) for i in range(1, 80)) + ("80～",)

SKILL_REF_FILES_CORE: tuple[str, ...] = (
    "Item.bin",
    "Legion.bin",
    "Skill.bin",
    "Person.bin",
    "Growth.bin",
    "Costume.bin",
)

# ---------------------------------------------------------------------------
# Helper constructors for static field specs
# ---------------------------------------------------------------------------


def _f(name: str, value_kind: ValueKind) -> FieldTypeSpec:
    return FieldTypeSpec(name=name, value_kind=value_kind)


def _expand_groups(groups: tuple[FieldRefGroupSpec, ...]) -> tuple[FieldRefSpec, ...]:
    out: list[FieldRefSpec] = []
    for grp in groups:
        for fn in grp.files:
            for fld in grp.fields:
                out.append(
                    FieldRefSpec(
                        file=fn,
                        table=grp.table,
                        field=fld.name,
                        target_kind=grp.target_kind,
                        value_kind=fld.value_kind,
                        evidence=grp.evidence,
                        ignore_self_key=grp.ignore_self_key,
                    )
                )
    return tuple(out)


def _index_specs_by_key(
    specs: tuple[FieldRefSpec, ...],
    label: str,
) -> Mapping[tuple[str, str, str, str], FieldRefSpec]:
    reg: dict[tuple[str, str, str, str], FieldRefSpec] = {}
    for spec in specs:
        key = (spec.file, spec.table, spec.field, spec.target_kind)
        if key in reg:
            raise ValueError(f"Duplicate {label} entry: {key}")
        reg[key] = spec
    return MappingProxyType(reg)


# ---------------------------------------------------------------------------
# Layer 1: Merge confirmed reference groups (42 groups -> 174 expanded specs)
# ---------------------------------------------------------------------------

MERGE_CONFIRMED_REF_GROUPS: tuple[FieldRefGroupSpec, ...] = (
    # Item.bin / Item_P0.bin / Item_P1.bin
    FieldRefGroupSpec(
        ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
        "アイテム",
        (_f("修理素材", "scalar"), _f("錬成先", "scalar"), _f("錬成素材", "scalar"), _f("変換先", "scalar")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
        "アイテム",
        (
            _f("使用スキル", "scalar"),
            _f("装備スキル", "list1d"),
            _f("所持スキル", "list1d"),
            _f("付与スキル", "list1d"),
            _f("解除スキル", "list1d"),
            _f("必要スキル", "list1d"),
            _f("禁止スキル", "list1d"),
        ),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
        "店",
        (_f("アイテム", "scalar"), _f("交換対象", "list1d")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Item.bin", "Item_P0.bin", "Item_P1.bin"),
        "抽選",
        (_f("アイテム", "scalar"),),
        "IID",
    ),
    # Job.bin
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        tuple(_f(fn, "scalar") for fn in JOB_REF_FIELDS),
        "JID",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        (_f("CC必要アイテム", "scalar"), _f("CC表示武器", "scalar"), _f("専用装備", "list1d")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        tuple(_f(fn, "list1d") for fn in JOB_SKILL_ARRAY_FIELD_NAMES),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        (_f("CC禁止キャラ", "list1d"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        (_f("乗り物", "scalar"),),
        "RID",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "兵種",
        (_f("支援効果", "scalar"),),
        "SUPPORT",
    ),
    FieldRefGroupSpec(
        ("Job.bin",),
        "乗り物",
        tuple(_f(fn, "list1d") for fn in JOB_RIDE_SKILL_ARRAY_FIELD_NAMES),
        "SID",
    ),
    # Person.bin
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (_f("兵種", "scalar"), _f("前期デフォルト兵種", "list1d"), _f("後期デフォルト兵種", "list1d")),
        "JID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (
            _f("初期アイテム", "list1d"),
            _f("落下アイテム", "list1d"),
            _f("落下アイテム3部", "list1d"),
            _f("固有アイテム", "list1d"),
            _f("強制魔法", "list1d"),
            _f("除外魔法", "list1d"),
        ),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (_f("アセット流用", "scalar"), _f("オリジナル", "scalar")),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (_f("強制スキル", "list1d"), _f("除外スキル", "list1d"), _f("強制戦技", "list1d"), _f("除外戦技", "list1d")),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (_f("自動騎乗", "scalar"),),
        "RID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "個人",
        (_f("支援関係", "scalar"),),
        "REL_RID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "難易度差分",
        (_f("障壁アイテム", "list1d"), _f("障壁アイテム#2", "list1d"), _f("障壁アイテム#3", "list1d")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "難易度差分",
        (
            _f("初期スキル", "list1d"),
            _f("潜在スキル", "list2d"),
            _f("初期スキル#2", "list1d"),
            _f("潜在スキル#2", "list2d"),
            _f("初期スキル#3", "list1d"),
            _f("潜在スキル#3", "list2d"),
        ),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "おまかせ装備",
        (_f("個人", "scalar"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Person.bin",),
        "おまかせ装備",
        (_f("専用装備", "list1d"),),
        "IID",
    ),
    # Reliance.bin
    FieldRefGroupSpec(
        ("Reliance.bin",),
        "特殊支援",
        (_f("対象１", "scalar"), _f("対象２", "scalar")),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Reliance.bin",),
        "支援会話",
        (_f("対象１", "scalar"), _f("対象２", "scalar"), _f("いずれか加入", "list1d")),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Reliance.bin",),
        "連携掛合",
        (_f("話者", "scalar"), _f("対象", "scalar")),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Reliance.bin",),
        "スカウト",
        (_f("必要アイテム", "scalar"),),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Reliance.bin",),
        "トビヤススカウト",
        (_f("渡す飲み物", "list1d"),),
        "IID",
    ),
    # Skill.bin / Skill_P0.bin / Skill_P1.bin
    FieldRefGroupSpec(
        ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
        "スキル",
        (
            _f("同時習得スキル", "list1d"),
            _f("付与効果スキル", "list1d"),
            _f("必要スキル", "list2d"),
            _f("無効スキル", "list2d"),
            _f("必要スキル#2", "list2d"),
            _f("無効スキル#2", "list2d"),
            _f("強化スキル", "scalar"),
            _f("バーストスキル", "scalar"),
            _f("耐性スキル", "scalar"),
            _f("増強無効化", "scalar"),
            _f("継続行動条件", "scalar"),
            _f("配置条件", "scalar"),
        ),
        "SID",
        ignore_self_key=True,
    ),
    FieldRefGroupSpec(
        ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
        "スキル",
        (_f("強制装備", "scalar"), _f("強化素材", "scalar"), _f("伝授素材", "scalar")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
        "スキル",
        (_f("召喚対象", "scalar"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"),
        "加護",
        (_f("レベル１", "scalar"), _f("レベル２", "scalar"), _f("レベル３", "scalar")),
        "SID",
    ),
    # Legion.bin
    FieldRefGroupSpec(
        ("Legion.bin",),
        "軍団兵",
        (_f("計略", "scalar"), _f("追加スキル", "list1d")),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Legion.bin",),
        "軍団兵",
        (_f("装備", "list1d"),),
        "IID",
    ),
    # Costume.bin
    FieldRefGroupSpec(
        ("Costume.bin",),
        "衣装制限",
        (_f("禁止スキル", "scalar"),),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Costume.bin",),
        "衣装制限",
        (_f("禁止キャラ", "scalar"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Costume.bin",),
        "衣装制限",
        (_f("禁止兵種", "scalar"),),
        "JID",
    ),
    # Growth.bin
    FieldRefGroupSpec(
        ("Growth.bin",),
        "技能習得",
        (_f("スキル", "scalar"),),
        "SID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "自動成長兵種判定",
        (_f("兵種", "scalar"),),
        "JID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "自動成長兵種判定",
        (_f("限定対象", "scalar"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "自動成長付与アイテム",
        (
            _f("技能レベルS", "scalar"),
            _f("技能レベルA", "scalar"),
            _f("技能レベルB", "scalar"),
            _f("技能レベルC", "scalar"),
            _f("技能レベルD", "scalar"),
            _f("技能レベルE", "scalar"),
        ),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "自動成長主人公付与アイテム",
        (_f("個人", "scalar"),),
        "PID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "自動成長主人公付与アイテム",
        (_f("条件付き付与", "list1d"), _f("無条件付与", "list1d")),
        "IID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "2部支給アイテム",
        (_f("アイテム", "list1d"),),
        "IID",
    ),
)

MERGE_CONFIRMED_REF_SPECS: tuple[FieldRefSpec, ...] = _expand_groups(MERGE_CONFIRMED_REF_GROUPS)
MERGE_CONFIRMED_REF_BY_KEY: Mapping[tuple[str, str, str, str], FieldRefSpec] = _index_specs_by_key(
    MERGE_CONFIRMED_REF_SPECS,
    "MERGE_CONFIRMED_REF_BY_KEY",
)

# ---------------------------------------------------------------------------
# Extra confirmed reference groups outside mod_merge._CONFIRMED_REF_SPECS
# (Consistency checks only; MUST NEVER be used to auto-generate write permissions.)
# ---------------------------------------------------------------------------

EXTRA_CONFIRMED_REF_GROUPS: tuple[FieldRefGroupSpec, ...] = (
    # Dispos/*.bin :: 配置
    FieldRefGroupSpec(
        ("Dispos/*.bin",),
        "配置",
        tuple(_f(ik, "scalar") for ik, _dk in DISPOS_ITEM_SLOTS),
        "IID",
    ),
    FieldRefGroupSpec(("Dispos/*.bin",), "配置", (_f("個人", "scalar"),), "PID"),
    FieldRefGroupSpec(("Dispos/*.bin",), "配置", (_f("軍団兵", "scalar"),), "LID"),
    FieldRefGroupSpec(("Dispos/*.bin",), "配置", (_f("乗り物", "scalar"),), "RID"),
    # Profile.bin :: プロフィール
    FieldRefGroupSpec(
        ("Profile.bin",),
        "プロフィール",
        (_f("贈り物_好", "list1d"), _f("贈り物_嫌", "list1d")),
        "IID",
    ),
    # Growth.bin :: 成長リスト (80 levels * {JID, IID} = 160 entries)
    FieldRefGroupSpec(
        ("Growth.bin",),
        "成長リスト",
        tuple(_f(lvl, "growth_token") for lvl in GROWTH_LIST_LEVELS),
        "JID",
    ),
    FieldRefGroupSpec(
        ("Growth.bin",),
        "成長リスト",
        tuple(_f(lvl, "growth_token") for lvl in GROWTH_LIST_LEVELS),
        "IID",
    ),
)

ALL_CONFIRMED_REF_SPECS: tuple[FieldRefSpec, ...] = (
    MERGE_CONFIRMED_REF_SPECS + _expand_groups(EXTRA_CONFIRMED_REF_GROUPS)
)
ALL_CONFIRMED_REF_BY_KEY: Mapping[tuple[str, str, str, str], FieldRefSpec] = _index_specs_by_key(
    ALL_CONFIRMED_REF_SPECS,
    "ALL_CONFIRMED_REF_BY_KEY",
)


def iter_merge_confirmed_ref_tuples() -> tuple[tuple[tuple[str, ...], str, tuple[str, ...], str, bool], ...]:
    """Return the exact 42 legacy 5-tuples consumed by `mod_merge._CONFIRMED_REF_SPECS`."""
    return tuple(
        (grp.files, grp.table, tuple(fld.name for fld in grp.fields), grp.target_kind, grp.ignore_self_key)
        for grp in MERGE_CONFIRMED_REF_GROUPS
    )


# ---------------------------------------------------------------------------
# Confirmed Dispos/*.bin::配置 AI behavior argument reference specs
# ---------------------------------------------------------------------------

DISPOS_AI_ARG_SPECS: Mapping[tuple[str, str, str], tuple[str, int]] = MappingProxyType({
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
})


# ---------------------------------------------------------------------------
# Managed reference locations (pure path predicate, zero I/O)
# ---------------------------------------------------------------------------

MANAGED_TABLES: Mapping[str, frozenset[str]] = MappingProxyType({
    "Item.bin": frozenset({"アイテム", "店", "抽選"}),
    "Legion.bin": frozenset({"軍団兵"}),
    "Skill.bin": frozenset({"スキル", "加護", "範囲"}),
    "Job.bin": frozenset({"兵種", "乗り物", "支援効果"}),
    "Person.bin": frozenset({"個人"}),
    "Growth.bin": frozenset({"成長リスト", "技能習得"}),
    "Costume.bin": frozenset({"衣装制限"}),
    "AssetTable.bin": frozenset({"アセットテーブル", "容姿情報"}),
    "Profile.bin": frozenset({"プロフィール"}),
    "Reliance.bin": frozenset({"支援一覧", "支援会話"}),
})


def is_managed_ref_location(
    file_rel: str,
    table: str,
    *,
    editable_dispos_stems: Collection[str] | None = None,
) -> bool:
    rel = file_rel.removeprefix("GameData/")
    if rel.startswith("Dispos/"):
        stem = Path(rel).stem
        return (
            table == "配置"
            and stem != "Dummy"
            and not stem.endswith("_Display")
            and (editable_dispos_stems is None or stem in editable_dispos_stems)
        )
    return table in MANAGED_TABLES.get(rel, ())


def managed_file(rel: str, stems: Collection[str] | None) -> bool:
    return (
        rel in MANAGED_TABLES
        or rel == "BattleField.bin"
        or is_managed_ref_location(rel, "配置", editable_dispos_stems=stems)
    )
