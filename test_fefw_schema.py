"""Unit and structural guards for fefw_schema.py (Phase 2 SSOT).

Contains zero real game data: static digests were precomputed from commit 90febe3,
and extract_bin_skill_refs boundary cases use synthetic in-memory BinFile objects.
"""
from __future__ import annotations

import ast
import collections
from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

import fefw_schema as schema
import gamedata_bin as gb
import job_config as jc
import map_config as mc
import mod_global_save as mgs
import mod_merge as mm
import mod_ref_guard as mrg
import mod_ref_index as mri
import mod_ref_replace as mrr
import person_config as pc
import skill_config as skc

ROOT = Path(__file__).resolve().parent

# Canonical JSON SHA-256 digests precomputed from baseline commit 90febe3 (no game data).
DIGEST_RAW_MERGE_REF_SPECS_42 = "1b59a5b57e76fbf9897871844d0ce90c81e506e02e987d8924ca9bcbce1c39de"
DIGEST_EXPANDED_MERGE_174_NO_VK = "199083b0945623fe227542b77a054773a7e4b51a81e8b70709255b876cd3cc4b"
DIGEST_EXPANDED_MERGE_174_WITH_VK = "af2ca1313fc7faf6810ddf4c5c85cc517ccc21595eba3dea393fbe86168b1ca7"
DIGEST_EXTRA_CONFIRMED_SORTED = "525c85b9e200bb660b40c15b423f8044704e26aa849eac2d31e33451feb99807"
DIGEST_COMPANION_DEP_MAP = "96379209df4aa4ad61aed6caa3dedfc8dc38eae8b8785e6a73a614e37aa5eeff"
DIGEST_DEF_CATALOG_FILES = "f0dd6a25ad382625fb9d073cc47ce9ce4164fab1015244bd2e527e65e7aa2533"
DIGEST_DISPOS_AI_ARG_SPECS = "2e098cf19bf35c9c8021385492fe0d89c2524efc7bd5ba072d4c25db0bc98ef7"
DIGEST_REPLACEABLE_FIELDS_243 = "2f2832138ab4bc51d5bd4fb7836f79b9da8f511586a3f19b312010c13059e974"
DIGEST_MANAGED_TABLES = "2a791e382644ce851009933395d3f3fb432c4cf662b77060042c3cac3e0ccbd8"
DIGEST_CONSTANTS_BUNDLE = "1e093a112f553d8468371f6e830e1f12b6a457425e017b6af391b0e195377bc4"


def _sha256_json(obj: object) -> str:
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _make_row(key: str, values: dict) -> gb.Row:
    return gb.Row(key=key, idx=0, kind_flag=0, sub_flag=0, excel_row=1, extra_q3=0, values=values, in_sheet_tbl=0)


def _make_table(name: str, rows: list[gb.Row], *, kind: int = 1, groups: list[gb.Group] | None = None) -> gb.Table:
    return gb.Table(name=name, version=1, kind=kind, row_size=0, fields=[], rows=rows, groups=groups or [])


def _make_bin(*tables: gb.Table) -> gb.BinFile:
    return gb.BinFile(tables=list(tables), header_extra=b"")


class TestFefwSchemaAstAndPurity(unittest.TestCase):
    def test_pure_stdlib_imports_and_no_io(self) -> None:
        allowed = {"__future__", "dataclasses", "pathlib", "types", "typing"}
        src = (ROOT / "fefw_schema.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Relative imports are disallowed in fefw_schema.py")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"open", "__import__", "eval", "exec"})
                elif isinstance(node.func, ast.Attribute):
                    self.assertNotIn(
                        node.func.attr,
                        {"open", "read_text", "write_text", "read_bytes", "write_bytes", "iterdir", "glob", "rglob"},
                    )
        self.assertTrue(imported.issubset(allowed), f"Unexpected imports: {sorted(imported - allowed)}")

    def test_mod_ref_index_does_not_import_mod_ref_guard(self) -> None:
        src = (ROOT / "mod_ref_index.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        guard_lines: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "mod_ref_guard":
                        guard_lines.append(node.lineno)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] == "mod_ref_guard":
                    guard_lines.append(node.lineno)
        self.assertEqual(guard_lines, [], f"mod_ref_index still imports mod_ref_guard at lines {guard_lines}")
        person_lines: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "person_config":
                        person_lines.append(node.lineno)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] == "person_config":
                    person_lines.append(node.lineno)
        self.assertEqual(person_lines, [], f"mod_ref_index still imports person_config at lines {person_lines}")

    def test_immutability(self) -> None:
        spec = schema.MERGE_CONFIRMED_REF_SPECS[0]
        grp = schema.MERGE_CONFIRMED_REF_GROUPS[0]
        fld = grp.fields[0]
        with self.assertRaises(FrozenInstanceError):
            spec.field = "X"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            grp.table = "X"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            fld.name = "X"  # type: ignore[misc]
        for mapping in (
            schema.ENTITY_TYPE_LABELS,
            schema.ENTITY_DEF_LOCS,
            schema.DEF_CATALOG_FILES,
            schema.SENTINELS_BY_KIND,
            schema.MERGE_CONFIRMED_REF_BY_KEY,
            schema.ALL_CONFIRMED_REF_BY_KEY,
            schema.DISPOS_AI_ARG_SPECS,
            schema.MANAGED_TABLES,
        ):
            with self.assertRaises(TypeError):
                mapping["__invalid__"] = None  # type: ignore[index]

    def test_ci_workflow_module_lists(self) -> None:
        checks_text = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        m = re.search(r"for name in \((.*?)\):", checks_text, re.S)
        self.assertIsNotNone(m)
        checks_mods = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(len(checks_mods), 49)
        self.assertIn("fefw_schema", checks_mods)
        self.assertIn("mod_tool", checks_mods)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 53, f"{label} module list count mismatch")
            self.assertIn("fefw_schema", mods, label)
            self.assertNotIn("mod_tool", mods, label)


class TestFefwSchemaBaselineDigestsAndInvariants(unittest.TestCase):
    def test_precomputed_90febe3_digests(self) -> None:
        raw = [[list(f), t, list(fs), tk, ign] for f, t, fs, tk, ign in schema.iter_merge_confirmed_ref_tuples()]
        exp_no_vk = [[s.file, s.table, s.field, s.target_kind, s.ignore_self_key] for s in schema.MERGE_CONFIRMED_REF_SPECS]
        exp_vk = [
            [s.file, s.table, s.field, s.target_kind, s.value_kind, s.ignore_self_key]
            for s in schema.MERGE_CONFIRMED_REF_SPECS
        ]
        extra_sorted = sorted(
            [s.file, s.table, s.field, s.target_kind, s.value_kind]
            for s in schema.ALL_CONFIRMED_REF_SPECS[len(schema.MERGE_CONFIRMED_REF_SPECS) :]
        )
        comp = {k: list(v) for k, v in sorted(mm._build_companion_dep_map().items())}
        dcat = {k: list(v) for k, v in sorted(schema.DEF_CATALOG_FILES.items())}
        ai = [[a, b, c, v[0], v[1]] for (a, b, c), v in sorted(schema.DISPOS_AI_ARG_SPECS.items())]
        wl = [
            [
                v.file_scope, v.table, v.field, v.entity_type, v.value_kind,
                v.expected_ftype, v.clear_mode, v.paired_field, v.paired_mode,
                v.dedup_on_replace, v.forbid_self_ref,
            ]
            for _k, v in sorted(mrr.REPLACEABLE_FIELDS.items())
        ]
        managed = {k: sorted(v) for k, v in sorted(schema.MANAGED_TABLES.items())}

        self.assertEqual(_sha256_json(raw), DIGEST_RAW_MERGE_REF_SPECS_42)
        self.assertEqual(_sha256_json(exp_no_vk), DIGEST_EXPANDED_MERGE_174_NO_VK)
        self.assertEqual(_sha256_json(exp_vk), DIGEST_EXPANDED_MERGE_174_WITH_VK)
        self.assertEqual(_sha256_json(extra_sorted), DIGEST_EXTRA_CONFIRMED_SORTED)
        self.assertEqual(_sha256_json(comp), DIGEST_COMPANION_DEP_MAP)
        self.assertEqual(_sha256_json(dcat), DIGEST_DEF_CATALOG_FILES)
        self.assertEqual(_sha256_json(ai), DIGEST_DISPOS_AI_ARG_SPECS)
        self.assertEqual(_sha256_json(wl), DIGEST_REPLACEABLE_FIELDS_243)
        self.assertEqual(_sha256_json(managed), DIGEST_MANAGED_TABLES)

        constants = {
            "ENTITY_TYPES": list(mri.ENTITY_TYPES),
            "ENTITY_PREFIXES": list(mri.ENTITY_PREFIXES),
            "ENTITY_TYPE_LABELS": dict(mri.ENTITY_TYPE_LABELS),
            "CORE_MSBT_NAMES": list(mri.CORE_MSBT_NAMES),
            "KNOWN_NON_TABLE_BINS": sorted(mri.KNOWN_NON_TABLE_BINS),
            "REF_INDEX_SENTINELS": sorted(mri._SENTINEL_EXACT),
            "MANAGED": {k: sorted(v) for k, v in sorted(mrg.MANAGED.items())},
            "ENTITY_DEF_LOCS": {k: list(v) for k, v in sorted(mrr._ENTITY_DEF_LOCS.items())},
            "DISPOS_ITEM_SLOTS": [list(x) for x in mrr._DISPOS_ITEM_SLOTS],
            "MAP_ITEM_SLOTS": [list(x) for x in mc.ITEM_SLOTS],
            "JOB_REF_FIELDS": list(jc.REF_FIELDS),
            "JOB_SKILL_ARRAY_FIELDS": [list(x) for x in jc.SKILL_ARRAY_FIELDS],
            "JOB_RIDE_SKILL_ARRAY_FIELDS": [list(x) for x in jc.RIDE_SKILL_ARRAY_FIELDS],
            "GROWTH_LIST_LEVELS": list(pc.GROWTH_LIST_LEVELS),
            "SKILL_SENTINELS": sorted(mgs._SKILL_SENTINELS),
            "JOB_SENTINELS": sorted(mgs._JOB_SENTINELS),
            "ITEM_SENTINELS": sorted(mgs._ITEM_SENTINELS),
            "RIDE_SENTINELS": sorted(mgs._RIDE_SENTINELS),
            "LEGION_SENTINELS": sorted(mgs._LEGION_SENTINELS),
            "PERSON_SENTINELS": sorted(mm._PERSON_SENTINELS),
        }
        self.assertEqual(_sha256_json(constants), DIGEST_CONSTANTS_BUNDLE)

    def test_independent_sentinel_sets(self) -> None:
        self.assertEqual(schema.SKILL_SENTINELS, frozenset({"", "SID_無し"}))
        self.assertEqual(schema.JOB_SENTINELS, frozenset({"", "JID_無し"}))
        self.assertEqual(schema.ITEM_SENTINELS, frozenset({"", "IID_無し"}))
        self.assertEqual(schema.PERSON_SENTINELS, frozenset({"", "PID_無し"}))
        self.assertEqual(schema.RIDE_SENTINELS, frozenset({"", "RID_無し"}))
        self.assertEqual(schema.LEGION_SENTINELS, frozenset({"", "LID_無し"}))
        self.assertEqual(
            dict(schema.SENTINELS_BY_KIND),
            {
                "SID": frozenset({"", "SID_無し"}),
                "JID": frozenset({"", "JID_無し"}),
                "IID": frozenset({"", "IID_無し"}),
                "PID": frozenset({"", "PID_無し"}),
                "RID": frozenset({"", "RID_無し"}),
                "LID": frozenset({"", "LID_無し"}),
                "REL_RID": frozenset({"", "RID_無し"}),
            },
        )
        self.assertEqual(
            schema.REF_INDEX_SENTINELS,
            frozenset({"", ">", "IID_無し", "SID_無し", "PID_無し", "JID_無し", "LID_無し", "AID_無し", "なし"}),
        )

    def test_mixed_value_kind_groups_and_cardinality_diff_stats(self) -> None:
        self.assertEqual(len(schema.MERGE_CONFIRMED_REF_GROUPS), 42)
        self.assertEqual(len(schema.MERGE_CONFIRMED_REF_SPECS), 174)
        self.assertEqual(len(schema.MERGE_CONFIRMED_REF_BY_KEY), 174)
        self.assertEqual(len(schema.ALL_CONFIRMED_REF_SPECS), 344)
        self.assertEqual(len(schema.ALL_CONFIRMED_REF_BY_KEY), 344)
        self.assertEqual(len(mrr.REPLACEABLE_FIELDS), 243)

        growth_specs = [
            s for s in schema.ALL_CONFIRMED_REF_SPECS if s.file == "Growth.bin" and s.table == "成長リスト"
        ]
        self.assertEqual(len(growth_specs), 160)
        self.assertEqual({s.target_kind for s in growth_specs}, {"JID", "IID"})
        self.assertEqual({s.value_kind for s in growth_specs}, {"growth_token"})

        mixed = sorted(
            (grp.files[0], grp.table, grp.target_kind)
            for grp in schema.MERGE_CONFIRMED_REF_GROUPS
            if len({f.value_kind for f in grp.fields}) > 1
        )
        self.assertEqual(
            mixed,
            sorted([
                ("Item.bin", "アイテム", "SID"),
                ("Item.bin", "店", "IID"),
                ("Job.bin", "兵種", "IID"),
                ("Person.bin", "個人", "JID"),
                ("Person.bin", "難易度差分", "SID"),
                ("Reliance.bin", "支援会話", "PID"),
                ("Skill.bin", "スキル", "SID"),
                ("Legion.bin", "軍団兵", "SID"),
            ]),
        )
        # Specifically verify Person.bin / 難易度差分 (SID) has both list1d and list2d.
        diff_grp = next(
            g for g in schema.MERGE_CONFIRMED_REF_GROUPS
            if g.files == ("Person.bin",) and g.table == "難易度差分" and g.target_kind == "SID"
        )
        self.assertEqual({f.value_kind for f in diff_grp.fields}, {"list1d", "list2d"})

        # Exact set-difference statistics using (file_scope, table, field, target_kind).
        merge_keys = set(schema.MERGE_CONFIRMED_REF_BY_KEY)
        merge_nondlc = {k for k in merge_keys if "_P0" not in k[0] and "_P1" not in k[0]}
        wl_keys = set(mrr.REPLACEABLE_FIELDS)
        self.assertEqual(len(merge_nondlc - wl_keys), 34)
        self.assertEqual(
            dict(collections.Counter(k[0] for k in (merge_nondlc - wl_keys))),
            {"Growth.bin": 12, "Job.bin": 3, "Person.bin": 13, "Reliance.bin": 6},
        )
        self.assertEqual(len(wl_keys - merge_keys), 169)
        self.assertEqual(
            dict(collections.Counter(k[0] for k in (wl_keys - merge_keys))),
            {"Dispos/*.bin": 7, "Profile.bin": 2, "Growth.bin": 160},
        )

    def test_whitelist_is_strict_confirmed_subset(self) -> None:
        all_by_key = schema.ALL_CONFIRMED_REF_BY_KEY
        self.assertTrue(set(mrr.REPLACEABLE_FIELDS).issubset(all_by_key))
        self.assertLess(len(mrr.REPLACEABLE_FIELDS), len(all_by_key))
        for key, wl_spec in mrr.REPLACEABLE_FIELDS.items():
            ref_spec = all_by_key[key]
            self.assertEqual(ref_spec.evidence, "confirmed", key)
            self.assertEqual(wl_spec.value_kind, ref_spec.value_kind, key)

    def test_cross_module_constant_sync(self) -> None:
        self.assertIs(mrg.MANAGED, schema.MANAGED_TABLES)
        self.assertIs(mrg.is_managed_ref_location, schema.is_managed_ref_location)
        self.assertIs(mrg.managed_file, schema.managed_file)

        self.assertEqual(mri.ENTITY_TYPES, schema.ENTITY_TYPES)
        self.assertEqual(mri.ENTITY_PREFIXES, schema.ENTITY_PREFIXES)
        self.assertEqual(mri.ENTITY_TYPE_LABELS, dict(schema.ENTITY_TYPE_LABELS))
        self.assertEqual(mri.CORE_MSBT_NAMES, schema.CORE_MSBT_NAMES)
        self.assertEqual(mri.KNOWN_NON_TABLE_BINS, schema.KNOWN_NON_TABLE_BINS)
        self.assertEqual(mri._SENTINEL_EXACT, schema.REF_INDEX_SENTINELS)

        self.assertEqual(mgs._SKILL_SENTINELS, schema.SKILL_SENTINELS)
        self.assertEqual(mgs._JOB_SENTINELS, schema.JOB_SENTINELS)
        self.assertEqual(mgs._ITEM_SENTINELS, schema.ITEM_SENTINELS)
        self.assertEqual(mgs._RIDE_SENTINELS, schema.RIDE_SENTINELS)
        self.assertEqual(mgs._LEGION_SENTINELS, schema.LEGION_SENTINELS)

        self.assertEqual(mm._PERSON_SENTINELS, schema.PERSON_SENTINELS)
        self.assertIs(mm._DEF_CATALOG_FILES, schema.DEF_CATALOG_FILES)
        self.assertIs(mm._DISPOS_AI_ARG_SPECS, schema.DISPOS_AI_ARG_SPECS)
        self.assertEqual(mm._CONFIRMED_REF_SPECS, schema.iter_merge_confirmed_ref_tuples())

        self.assertIs(mrr._ENTITY_DEF_LOCS, schema.ENTITY_DEF_LOCS)
        self.assertIs(mrr._DISPOS_ITEM_SLOTS, schema.DISPOS_ITEM_SLOTS)

        self.assertEqual(jc.REF_FIELDS, schema.JOB_REF_FIELDS)
        self.assertEqual(tuple(k for k, _ in jc.SKILL_ARRAY_FIELDS), schema.JOB_SKILL_ARRAY_FIELD_NAMES)
        self.assertEqual(tuple(k for k, _ in jc.RIDE_SKILL_ARRAY_FIELDS), schema.JOB_RIDE_SKILL_ARRAY_FIELD_NAMES)
        self.assertEqual(pc.GROWTH_LIST_LEVELS, schema.GROWTH_LIST_LEVELS)
        self.assertEqual(tuple(mc.ITEM_SLOTS), schema.DISPOS_ITEM_SLOTS)

    def test_is_managed_ref_location_and_managed_file_matrix(self) -> None:
        stems = frozenset({"S01", "S02"})
        loc_cases = [
            ("Item.bin", "アイテム", None, True),
            ("GameData/Item.bin", "店", None, True),
            ("Item.bin", "未知表", None, False),
            ("Item_P0.bin", "アイテム", None, False),
            ("Person.bin", "個人", None, True),
            ("Person.bin", "難易度差分", None, False),
            ("AssetTable.bin", "容姿情報", None, True),
            ("AssetTable.bin", "アセット情報", None, False),
            ("Growth.bin", "成長リスト", None, True),
            ("Growth.bin", "自動成長兵種判定", None, False),
            ("BattleField.bin", "戦場", None, False),
            ("Gmap/Data.bin", "任意", None, False),
            ("Dispos/S01.bin", "配置", stems, True),
            ("GameData/Dispos/S01.bin", "配置", stems, True),
            ("Dispos/S99.bin", "配置", stems, False),
            ("Dispos/S99.bin", "配置", None, True),
            ("Dispos/S01.bin", "別表", stems, False),
            ("Dispos/Dummy.bin", "配置", None, False),
            ("Dispos/S01_Display.bin", "配置", None, False),
            ("Dispos/S01_Display.bin", "配置", frozenset({"S01_Display"}), False),
        ]
        for file_rel, table, arg_stems, expected in loc_cases:
            with self.subTest(file_rel=file_rel, table=table, stems=arg_stems):
                self.assertEqual(
                    schema.is_managed_ref_location(file_rel, table, editable_dispos_stems=arg_stems),
                    expected,
                )

        file_cases = [
            ("Item.bin", stems, True),
            ("BattleField.bin", stems, True),
            ("Dispos/S01.bin", stems, True),
            ("Dispos/S99.bin", stems, False),
            ("Dispos/Dummy.bin", stems, False),
            ("Dispos/S01_Display.bin", stems, False),
            ("Dispos/S99.bin", None, True),
            ("Item_P0.bin", stems, False),
            ("Gmap/Data.bin", stems, False),
            ("GameData/Item.bin", stems, False),
        ]
        for rel, arg_stems, expected in file_cases:
            with self.subTest(rel=rel, stems=arg_stems):
                self.assertEqual(schema.managed_file(rel, arg_stems), expected)


class TestExtractBinSkillRefsSyntheticBoundaries(unittest.TestCase):
    def test_none_missing_tables_dlc_and_unregistered(self) -> None:
        self.assertEqual(skc.extract_bin_skill_refs(None, "Item.bin"), set())
        self.assertEqual(skc.extract_bin_skill_refs(_make_bin(), "Item.bin"), set())
        item_bf = _make_bin(_make_table("アイテム", [_make_row("IID_A", {"使用スキル": "SID_1"})]))
        self.assertEqual(skc.extract_bin_skill_refs(item_bf, "Item_P0.bin"), set())
        self.assertEqual(skc.extract_bin_skill_refs(item_bf, "Item_P1.bin"), set())
        skill_bf = _make_bin(_make_table("スキル", [_make_row("SID_A", {"強化スキル": "SID_2"})]))
        self.assertEqual(skc.extract_bin_skill_refs(skill_bf, "Skill_P0.bin"), set())
        self.assertEqual(skc.extract_bin_skill_refs(skill_bf, "Skill_P1.bin"), set())
        self.assertEqual(skc.extract_bin_skill_refs(skill_bf, "Job.bin"), set())
        self.assertEqual(skc.extract_bin_skill_refs(skill_bf, "Unknown.bin"), set())

    def test_item_and_legion_scalar_list_and_empty(self) -> None:
        item_bf = _make_bin(
            _make_table(
                "アイテム",
                [
                    _make_row(
                        "IID_1",
                        {
                            "使用スキル": "SID_USE",
                            "装備スキル": ["SID_EQ", "", None],
                            "所持スキル": [],
                            "付与スキル": ["SID_無し"],
                            "解除スキル": None,
                            "必要スキル": ["SID_REQ"],
                            "禁止スキル": ["SID_BAN"],
                        },
                    )
                ],
            )
        )
        # Preserve original behavior: Item.bin does not filter SID_無し.
        self.assertEqual(
            skc.extract_bin_skill_refs(item_bf, "Item.bin"),
            {"SID_USE", "SID_EQ", "SID_無し", "SID_REQ", "SID_BAN"},
        )

        legion_bf = _make_bin(
            _make_table(
                "軍団兵",
                [_make_row("LID_1", {"計略": "SID_GAMBIT", "追加スキル": ["", "SID_ADD", "SID_無し"]})],
            )
        )
        self.assertEqual(skc.extract_bin_skill_refs(legion_bf, "Legion.bin"), {"SID_GAMBIT", "SID_ADD", "SID_無し"})

    def test_person_recursive_nested_tuples_lists_and_sentinel_filter(self) -> None:
        person_bf = _make_bin(
            _make_table(
                "個人",
                [
                    _make_row(
                        "PID_1",
                        {
                            "強制スキル": ("SID_P1", ["", "SID_無し", ("SID_P2", 123, None)]),
                            "除外スキル": [],
                            "強制戦技": "SID_ART",
                            "除外戦技": "SID_無し",
                        },
                    )
                ],
            ),
            _make_table(
                "難易度差分",
                [
                    _make_row(
                        "PID_1",
                        {
                            "初期スキル": ["SID_D1", "SID_無し"],
                            "潜在スキル": (("SID_D2", ["SID_D3", ""]), "SID_D4"),
                            "初期スキル#2": [],
                            "潜在スキル#2": (),
                            "初期スキル#3": ["SID_D5"],
                            "潜在スキル#3": [[["SID_D6"]]],
                        },
                    )
                ],
            ),
        )
        self.assertEqual(
            skc.extract_bin_skill_refs(person_bf, "Person.bin"),
            {"SID_P1", "SID_P2", "SID_ART", "SID_D1", "SID_D2", "SID_D3", "SID_D4", "SID_D5", "SID_D6"},
        )

    def test_growth_kind2_kind1_and_costume_filter_sentinel(self) -> None:
        grp = gb.Group(
            name="GLID_1",
            idx=0,
            sub_flag=0,
            excel_row=1,
            extra_q3=0,
            rows=[
                _make_row("", {"スキル": "SID_G1"}),
                _make_row("", {"スキル": "SID_無し"}),
                _make_row("", {"スキル": ""}),
            ],
        )
        growth_k2 = _make_bin(_make_table("技能習得", [], kind=2, groups=[grp]))
        self.assertEqual(skc.extract_bin_skill_refs(growth_k2, "Growth.bin"), {"SID_G1"})

        growth_k1 = _make_bin(
            _make_table("技能習得", [_make_row("", {"スキル": "SID_G2"}), _make_row("", {"スキル": "SID_無し"})], kind=1)
        )
        self.assertEqual(skc.extract_bin_skill_refs(growth_k1, "Growth.bin"), {"SID_G2"})

        costume_bf = _make_bin(
            _make_table(
                "衣装制限",
                [
                    _make_row("", {"禁止スキル": "SID_C1"}),
                    _make_row("", {"禁止スキル": "SID_無し"}),
                    _make_row("", {"禁止スキル": ""}),
                ],
            )
        )
        self.assertEqual(skc.extract_bin_skill_refs(costume_bf, "Costume.bin"), {"SID_C1"})

    def test_skill_self_filter_list2d_inner_list_only_and_kago_keeps_self(self) -> None:
        skill_bf = _make_bin(
            _make_table(
                "スキル",
                [
                    _make_row(
                        "SID_SELF",
                        {
                            "同時習得スキル": ["SID_SELF", "SID_SIMUL", ""],
                            "付与効果スキル": [],
                            "必要スキル": [["SID_SELF", "SID_REQ1", ""], ("SID_IGNORED_TUPLE",), "SID_IGNORED_STR", None],
                            "無効スキル": [["SID_NEG1"]],
                            "必要スキル#2": [],
                            "無効スキル#2": None,
                            "強化スキル": "SID_SELF",
                            "バーストスキル": "SID_BURST",
                            "耐性スキル": "",
                            "増強無効化": "SID_無し",
                            "継続行動条件": None,
                            "配置条件": "SID_POS",
                        },
                    )
                ],
            ),
            _make_table(
                "加護",
                [
                    _make_row(
                        "SID_KAGO",
                        {"レベル１": "SID_KAGO", "レベル２": "SID_K2", "レベル３": ""},
                    )
                ],
            ),
        )
        self.assertEqual(
            skc.extract_bin_skill_refs(skill_bf, "Skill.bin"),
            {"SID_SIMUL", "SID_REQ1", "SID_NEG1", "SID_BURST", "SID_無し", "SID_POS", "SID_KAGO", "SID_K2"},
        )


class TestGlobalSaveSkillRefOrder(unittest.TestCase):
    def test_skill_ref_files_core_exact_order(self) -> None:
        self.assertEqual(
            schema.SKILL_REF_FILES_CORE,
            ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Costume.bin"),
        )

    def test_validate_merged_outputs_reports_skill_bin_before_person_bin(self) -> None:
        def _make_entry(rel_path: str, source: str, cur_bf: gb.BinFile, base_bf: gb.BinFile) -> mgs.StagedEntry:
            return mgs.StagedEntry(
                rel_path=rel_path,
                source=source,
                kind="bin",
                data=b"",
                equals_vanilla=False,
                bin_file=cur_bf,
                base_bin=base_bf,
                van_bin=base_bf,
            )

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            (tmp_path / "GameData").mkdir()
            bundle = mgs.GlobalSessionBundle(vanilla_root=tmp_path)

            base_skill = _make_bin(_make_table("スキル", [_make_row("SID_OK", {"強化スキル": ""})]))
            bad_skill = _make_bin(_make_table("スキル", [_make_row("SID_OK", {"強化スキル": "SID_BAD_S"})]))
            base_person = _make_bin(_make_table("個人", [_make_row("PID_1", {"強制スキル": []})]))
            bad_person = _make_bin(_make_table("個人", [_make_row("PID_1", {"強制スキル": ["SID_BAD_P"]})]))

            both_bad = {
                "GameData/Skill.bin": _make_entry("GameData/Skill.bin", mgs.SOURCE_ITEM_SKILL, bad_skill, base_skill),
                "GameData/Person.bin": _make_entry("GameData/Person.bin", mgs.SOURCE_PERSON, bad_person, base_person),
            }
            only_person_bad = {
                "GameData/Skill.bin": _make_entry("GameData/Skill.bin", mgs.SOURCE_ITEM_SKILL, base_skill, base_skill),
                "GameData/Person.bin": _make_entry("GameData/Person.bin", mgs.SOURCE_PERSON, bad_person, base_person),
            }

            with mock.patch.object(mgs.gv, "verify_raw_bin_bytes", return_value=None):
                with self.assertRaises(mgs.GlobalValidationError) as ctx_both:
                    mgs._validate_merged_outputs(bundle, both_bad, mode="save", mod_data_root=None)
                self.assertIn("Skill.bin 新增引用了不存在的特技：SID_BAD_S", str(ctx_both.exception))

                with self.assertRaises(mgs.GlobalValidationError) as ctx_person:
                    mgs._validate_merged_outputs(bundle, only_person_bad, mode="save", mod_data_root=None)
                self.assertIn("Person.bin 新增引用了不存在的特技：SID_BAD_P", str(ctx_person.exception))


if __name__ == "__main__":
    unittest.main()
