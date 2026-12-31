"""Architectural, DAG, contract, facade-identity, and CI-manifest guards for Phase 5E.

Contains zero real game data and performs zero writes inside the repository.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import re
import subprocess
import sys
import typing
import unittest

import gamedata_bin as gb
import item_config as ic
import item_config_io as ic_io
import item_config_links as ic_links
import item_config_subtables as ic_sub
from mod_ui_widgets import BaseModEditorFrame, ItemPickerDialog, SkillPickerDialog
import msbt
import skill_config as skc
import skill_config_models as skc_models
import skill_config_refs as skc_refs
import skill_config_ui as skc_ui
import skill_config_ui_blessings as skc_ui_blessings
import skill_config_ui_ranges as skc_ui_ranges
import skill_config_ui_skills as skc_ui_skills

ROOT = Path(__file__).resolve().parent

HEADLESS_LAYER_RANK: dict[str, int] = {
    "skill_config_models": 0,
    "skill_config_refs": 1,
    "skill_config": 2,
}

HEADLESS_MODULES = tuple(HEADLESS_LAYER_RANK)

UI_LAYER_RANK: dict[str, int] = {
    "skill_config_ui_skills": 0,
    "skill_config_ui_ranges": 0,
    "skill_config_ui_blessings": 0,
    "skill_config_ui": 1,
}

UI_MIXIN_MODULES = (
    "skill_config_ui_skills",
    "skill_config_ui_ranges",
    "skill_config_ui_blessings",
)

UI_MODULES = tuple(UI_LAYER_RANK)

NEW_SKILL_CONFIG_MODULES = (
    "skill_config_models",
    "skill_config_refs",
    "skill_config_ui_skills",
    "skill_config_ui_ranges",
    "skill_config_ui_blessings",
)

ALL_SKILL_CONFIG_MODULES = (*HEADLESS_MODULES, *UI_MODULES)

# Exact 38 direct method names on SkillSessionMixin frozen from commit cf99a1f.
EXPECTED_SKILL_SESSION_METHODS: frozenset[str] = frozenset({
    "_extract_skill_bonuses", "_find_skill_delete_blockers", "_load_skills",
    "_rebuild_all_skills_list", "_rebuild_skill_baseline_maps", "_rebuild_skill_origin_cache",
    "_refresh_skill_cache_entries", "_refresh_skill_cache_for_msbt_label", "_skill_dependents_map",
    "_val_contains_token", "_validate_deleted_skills_before_persist",
    "_validate_saved_refs_against_target_skills", "base_skill_row_for", "clone_skill_row",
    "delete_added_skill_row", "describe_skill", "find_editable_skill_row",
    "find_shared_skill_text_users", "find_skill_references", "fork_skill_text_label",
    "range_picker_ids", "revert_skill_row", "set_creator_range_unlocked", "set_skill_msg_text",
    "skill_blessing_table", "skill_dlc_rows", "skill_field_label", "skill_help_preview",
    "skill_motion_table", "skill_msg_text", "skill_name", "skill_range_table",
    "skill_row_status", "skill_table", "update_blessing_row", "update_range_group",
    "update_skill_row", "vanilla_skill_row_for",
})

EXPECTED_SKILL_SESSION_STATIC_METHODS: tuple[str, ...] = (
    "skill_field_label",
    "_val_contains_token",
)

# Exact 75 method names on SkillConfigEditorFrame frozen from commit cf99a1f.
EXPECTED_SKILL_EDITOR_FRAME_METHODS: frozenset[str] = frozenset({
    "__init__", "_add_range_row", "_apply_blessing_edit", "_apply_range_edit",
    "_apply_skill_edit", "_build_blessings_pane", "_build_dlc_pane", "_build_ranges_pane",
    "_build_skill_core_tab", "_build_skill_links_assets_tab", "_build_skill_raw_tab",
    "_build_skills_pane", "_build_ui", "_clone_skill", "_collect_skill_form_updates",
    "_delete_skill", "_draw_range_canvas", "_ensure_skill_tab_populated", "_export_project",
    "_export_romfs", "_filter_skill_raw_fields", "_guard_blessing_switch_draft",
    "_guard_skill_switch_draft", "_has_skill_main_draft", "_init_blessings_sash",
    "_init_skills_sash", "_load_skill_tree_thumb", "_notify_data_changed", "_on_blessing_select",
    "_on_click_global_ref", "_on_dlc_select", "_on_range_canvas_click", "_on_range_select",
    "_on_skill_icon_field_changed", "_on_skill_select", "_on_skill_tab_changed",
    "_on_subview_change", "_pick_blessing_skill", "_pick_item", "_pick_romfs_dir", "_pick_skill",
    "_populate_local_fallback_skill_refs", "_populate_skill_form", "_populate_skill_raw_tab",
    "_refresh_blessing_detail", "_refresh_blessing_list", "_refresh_dlc_list",
    "_refresh_icon_combo_values", "_refresh_inline_skill_refs", "_refresh_range_list",
    "_refresh_skill_link_labels", "_refresh_skill_list", "_remove_range_row",
    "_render_skill_icon_preview", "_revert_skill", "_save_to_mod", "_schedule_skill_refresh",
    "_snapshot_blessing_form", "_snapshot_range_grid", "_snapshot_skill_form", "_svar",
    "_sync_display_checks_from_entry", "_sync_display_entry_from_checks", "_update_dirty_lbl",
    "apply_theme", "has_unapplied_draft", "has_unsaved_changes", "load_session",
    "on_global_ref_snapshot", "refresh_all_views", "select_blessing_by_id",
    "select_range_group", "select_skill_by_id", "set_romfs_dir", "set_session",
})

# Exact 35 L0 re-export symbols (28 constants + 1 dataclass + 6 pure functions).
MODEL_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "_ARG_TAG_RE",
    "SKILL_RANGE_ZH",
    "_BUILTIN_SKILL_ZH",
    "CREST_CONDITION_MAP",
    "SKILL_KIND_LABELS",
    "SKILL_FILTER_CATEGORIES",
    "SKILL_TIMING_LABELS",
    "SKILL_TARGET_LABELS",
    "SKILL_COMPARE_LABELS",
    "SKILL_STANCE_LABELS",
    "SKILL_ACTION_LABELS",
    "SKILL_SELECT_METHOD_LABELS",
    "SKILL_SELECT_TARGET_LABELS",
    "SKILL_EFFECT_TARGET_LABELS",
    "SKILL_EFFECT_LABELS",
    "SKILL_DISPLAY_BITS",
    "SKILL_COMBAT_FLAT_FIELDS",
    "SKILL_COMBAT_MUL_FIELDS",
    "SKILL_STAT_FLAT_FIELDS",
    "SKILL_STAT_MUL_FIELDS",
    "SKILL_GROWTH_STAT_FIELDS",
    "SKILL_SUB_STAT_FIELDS",
    "SKILL_LINKED_SINGLE_FIELDS",
    "SKILL_LINKED_ARRAY_FIELDS",
    "SKILL_LINKED_2D_FIELDS",
    "SKILL_ASSET_FIELDS",
    "SKILL_FIELD_ZH",
    "BLESSING_FIELD_ZH",
    "SkillRowStatus",
    "_has_cjk",
    "format_help_preview",
    "coerce_field_value",
    "classify_skill",
    "format_2d_skill_list",
    "parse_2d_skill_list",
)

MODEL_PURE_FUNCTIONS: tuple[str, ...] = (
    "_has_cjk",
    "format_help_preview",
    "coerce_field_value",
    "classify_skill",
    "format_2d_skill_list",
    "parse_2d_skill_list",
)

# Exact 6 L1 re-export symbols.
REF_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "_SKILL_REF_FILES_SET",
    "_SKILL_REF_SPECS_BY_FILE",
    "extract_bin_skill_refs",
    "_SkillRefSessionLike",
    "_build_skill_ref_index",
    "find_skill_references",
)


def _is_type_checking_if(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_imports(py_path: Path, *, include_type_checking: bool) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and not include_type_checking and _is_type_checking_if(node):
            for stmt in node.orelse:
                walk(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
            return
        if isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module.split(".")[0])
            elif node.level > 0:
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def _find_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index_counter = [0]
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        index[v] = index_counter[0]
        lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, set())):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            scc = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) >= 2:
                sccs.append(sorted(scc))

    for v in sorted(graph):
        if v not in index:
            strongconnect(v)
    return sorted(sccs)


def _direct_methods(cls: type) -> dict[str, object]:
    return {
        name: obj
        for name, obj in cls.__dict__.items()
        if isinstance(obj, (staticmethod, classmethod)) or callable(obj)
    }


def _direct_properties(cls: type) -> dict[str, property]:
    return {
        name: obj
        for name, obj in cls.__dict__.items()
        if isinstance(obj, property)
    }


class TestSkillConfigDagAndIsolation(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_SKILL_CONFIG_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_SKILL_CONFIG_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in skill_config subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in skill_config subsystem: {mutual_2}")

    def test_strict_layer_ordering_and_mixin_isolation(self) -> None:
        for label, ranks, host, req_deps in (
            ("headless", HEADLESS_LAYER_RANK, "skill_config", ("skill_config_models", "skill_config_refs")),
            ("ui", UI_LAYER_RANK, "skill_config_ui", UI_MIXIN_MODULES),
        ):
            universe = set(ranks)
            for mod, rank in sorted(ranks.items()):
                deps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True) & universe
                for dep in sorted(deps):
                    if dep == mod:
                        continue
                    self.assertLess(
                        ranks[dep], rank,
                        f"{label} layer violation: {mod} (L{rank}) imports {dep} (L{ranks[dep]})",
                    )
            host_imps = _collect_imports(ROOT / f"{host}.py", include_type_checking=False)
            for req in req_deps:
                self.assertIn(req, host_imps, f"{host} must import {req}")

        for mod in UI_MIXIN_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            self.assertNotIn("skill_config_ui", imps, f"{mod} must not import skill_config_ui")
            siblings = set(UI_MIXIN_MODULES) - {mod}
            self.assertEqual(sorted(imps & siblings), [], f"{mod} must not import sibling mixins")
            self.assertNotIn("mod_viewer", imps, f"{mod} must not import mod_viewer")
            self.assertNotIn("item_config", imps, f"{mod} must not import item_config")

    def test_headless_modules_isolated_from_ui_item_config_and_tkinter(self) -> None:
        forbidden = (*UI_MODULES, "mod_viewer", "mod_ref_ui", "tkinter", "item_config")
        for mod in HEADLESS_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            for bad in forbidden:
                self.assertNotIn(bad, imps, f"Headless module {mod} must not import {bad}")

        l0_path = ROOT / "skill_config_models.py"
        l0_imps = _collect_imports(l0_path, include_type_checking=True)
        non_stdlib_l0 = sorted(l0_imps - sys.stdlib_module_names)
        self.assertEqual(
            non_stdlib_l0,
            [],
            f"skill_config_models.py must only import stdlib modules (including TYPE_CHECKING), found: {non_stdlib_l0}",
        )
        l0_tree = ast.parse(l0_path.read_text(encoding="utf-8"), filename=l0_path.name)
        rel_imports_l0 = [
            (node.lineno, node.level, node.module)
            for node in ast.walk(l0_tree)
            if isinstance(node, ast.ImportFrom) and node.level > 0
        ]
        self.assertEqual(
            rel_imports_l0,
            [],
            f"skill_config_models.py must not use relative imports: {rel_imports_l0}",
        )

        l1_path = ROOT / "skill_config_refs.py"
        l1_imps = _collect_imports(l1_path, include_type_checking=True)
        allowed_l1_non_stdlib = {"fefw_schema", "gamedata_bin"}
        unexpected_l1 = sorted((l1_imps - sys.stdlib_module_names) - allowed_l1_non_stdlib)
        self.assertEqual(
            unexpected_l1,
            [],
            f"skill_config_refs.py unexpected non-stdlib imports: {unexpected_l1}",
        )
        for bad_l1 in ("skill_config", "skill_config_models", "item_config", "msbt", "mod_ref_guard", "tkinter"):
            self.assertNotIn(bad_l1, l1_imps, f"skill_config_refs.py must not import {bad_l1}")

        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import skill_config; "
                    "bad = [m for m in ('tkinter', 'skill_config_ui', 'skill_config_ui_skills', "
                    "'skill_config_ui_ranges', 'skill_config_ui_blessings', 'mod_viewer', "
                    "'mod_ref_ui', 'item_config') if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class TestSkillConfigPartitionsAndContracts(unittest.TestCase):
    def test_skill_session_mixin_and_retained_functions_contracts(self) -> None:
        self.assertEqual(
            ic.ItemConfigSession.__mro__[:5],
            (
                ic.ItemConfigSession,
                skc.SkillSessionMixin,
                ic_sub.ItemSubtablesMixin,
                ic_links.ItemLinkedEntitiesMixin,
                ic_io.ItemExportIoMixin,
            ),
        )

        sk_methods = _direct_methods(skc.SkillSessionMixin)
        self.assertEqual(len(sk_methods), 38)
        self.assertSetEqual(set(sk_methods), set(EXPECTED_SKILL_SESSION_METHODS))
        self.assertEqual(_direct_properties(skc.SkillSessionMixin), {})

        for name, raw_obj in sk_methods.items():
            fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
            typing.get_type_hints(fn_obj)

        for name in EXPECTED_SKILL_SESSION_STATIC_METHODS:
            self.assertIsInstance(inspect.getattr_static(skc.SkillSessionMixin, name), staticmethod, name)
            self.assertIsInstance(inspect.getattr_static(ic.ItemConfigSession, name), staticmethod, name)

        # P2-01: parse_range_grid and _decode_arg_text remain in L2 skill_config with original type contracts.
        self.assertEqual(skc.parse_range_grid.__module__, "skill_config")
        self.assertIs(typing.get_type_hints(skc.parse_range_grid)["group"], gb.Group)
        self.assertEqual(skc._decode_arg_text.__module__, "skill_config")
        self.assertIs(typing.get_type_hints(skc._decode_arg_text)["doc"], msbt.MsbtDocument)

        for fn_name in MODEL_PURE_FUNCTIONS:
            typing.get_type_hints(getattr(skc_models, fn_name))

        # Protocol and reference function type hints remain intact.
        self.assertIs(typing.get_type_hints(skc._build_skill_ref_index)["session"], skc._SkillRefSessionLike)
        self.assertIs(typing.get_type_hints(skc.find_skill_references)["session"], skc._SkillRefSessionLike)
        typing.get_type_hints(skc.extract_bin_skill_refs)

    def test_skill_editor_frame_partition_mro_and_type_hints(self) -> None:
        self.assertEqual(
            skc_ui.SkillConfigEditorFrame.__mro__[:5],
            (
                skc_ui.SkillConfigEditorFrame,
                skc_ui_skills.SkillMainTabUiMixin,
                skc_ui_ranges.SkillRangesUiMixin,
                skc_ui_blessings.SkillBlessingsDlcUiMixin,
                BaseModEditorFrame,
            ),
        )
        self.assertEqual(skc_ui.SkillConfigEditorFrame._managed_after_attrs, ("_skill_search_after_id",))

        specs = (
            (skc_ui_skills.SkillMainTabUiMixin, 28),
            (skc_ui_ranges.SkillRangesUiMixin, 9),
            (skc_ui_blessings.SkillBlessingsDlcUiMixin, 11),
            (skc_ui.SkillConfigEditorFrame, 27),
        )
        seen: dict[str, str] = {}
        total = 0
        for cls, expected_cnt in specs:
            dmethods = _direct_methods(cls)
            self.assertEqual(len(dmethods), expected_cnt, f"{cls.__name__}: {sorted(dmethods)}")
            total += len(dmethods)
            for name, raw_obj in dmethods.items():
                self.assertNotIn(name, seen, f"Duplicate method {name} in {cls.__name__} and {seen.get(name)}")
                seen[name] = cls.__name__
                if cls is not skc_ui.SkillConfigEditorFrame:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 75)
        self.assertSetEqual(set(seen), set(EXPECTED_SKILL_EDITOR_FRAME_METHODS))


class TestSkillConfigFacadeAndMonkeypatchSafety(unittest.TestCase):
    def test_facade_reexports_are_identical(self) -> None:
        self.assertEqual(len(MODEL_REEXPORT_SYMBOLS), 35)
        for sym in MODEL_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(skc, sym), f"skill_config missing {sym}")
            self.assertIs(getattr(skc, sym), getattr(skc_models, sym), f"skill_config.{sym} diverged")

        self.assertEqual(len(REF_REEXPORT_SYMBOLS), 6)
        for sym in REF_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(skc, sym), f"skill_config missing {sym}")
            self.assertIs(getattr(skc, sym), getattr(skc_refs, sym), f"skill_config.{sym} diverged")

        # P2-02: verify identity chain across item_config, skill_config, and skill_config_models.
        self.assertIs(ic.CREST_CONDITION_MAP, skc.CREST_CONDITION_MAP)
        self.assertIs(skc.CREST_CONDITION_MAP, skc_models.CREST_CONDITION_MAP)
        self.assertIs(ic._decode_arg_text, skc._decode_arg_text)

        self.assertIs(skc_ui._INTERNAL_SKILL_RE, skc_ui_skills._INTERNAL_SKILL_RE)
        self.assertIs(skc_ui.ItemPickerDialog, ItemPickerDialog)
        self.assertIs(skc_ui.SkillPickerDialog, SkillPickerDialog)

    def test_headless_modules_preserve_module_attribute_imports(self) -> None:
        self.assertIs(skc.gb, skc_refs.gb)

        watched = {"os", "shutil", "tempfile", "gamedata_bin", "msbt"}
        bad: list[tuple[str, int, str]] = []
        for mod in HEADLESS_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split(".")[0] in watched:
                        bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Disallowed from-imports breaking monkeypatching: {bad}")

    def test_ui_dialog_module_object_identity_and_no_direct_from_imports(self) -> None:
        for mod_obj in (skc_ui_skills, skc_ui_ranges, skc_ui_blessings):
            self.assertIs(skc_ui.messagebox, mod_obj.messagebox, mod_obj.__name__)
        self.assertIs(skc_ui.simpledialog, skc_ui_skills.simpledialog)
        self.assertTrue(hasattr(skc_ui, "filedialog"))

        forbidden_from = {
            "tkinter.messagebox",
            "tkinter.filedialog",
            "tkinter.colorchooser",
            "tkinter.simpledialog",
        }
        bad: list[tuple[str, int, str]] = []
        for mod in UI_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in forbidden_from:
                    bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Direct dialog from-imports break existing monkeypatches: {bad}")


class TestSkillConfigCiWorkflowLists(unittest.TestCase):
    def test_checks_and_release_workflows_include_all_new_modules(self) -> None:
        prod_modules = {
            p.stem for p in ROOT.glob("*.py")
            if not p.name.startswith("test_") and not p.name.startswith("build_")
        }
        expected_release_extras = {
            "tkinter", "tkinter.ttk", "PIL.Image", "PIL.PngImagePlugin", "texture2ddecoder", "zstandard",
        }
        expected_release_set = (prod_modules - {"mod_tool", "mod_viewer"}) | expected_release_extras

        checks_text = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        m = re.search(r"for name in \((.*?)\):", checks_text, re.S)
        self.assertIsNotNone(m)
        checks_mods = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(len(checks_mods), 84)
        self.assertEqual(len(checks_mods), len(set(checks_mods)), "Duplicate modules in checks.yml")
        self.assertEqual(set(checks_mods), prod_modules, "checks.yml module set mismatch")
        for mod in NEW_SKILL_CONFIG_MODULES:
            self.assertIn(mod, checks_mods, f"checks.yml missing {mod}")
        self.assertIn("test_skill_config_architecture", checks_text)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 88, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) mismatch")
            for mod in NEW_SKILL_CONFIG_MODULES:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]))


if __name__ == "__main__":
    unittest.main()
