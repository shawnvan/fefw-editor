"""Architectural, DAG, isolation, type-hint, facade-identity, and CI guards for Phase 5F.

Contains zero real game data and performs zero writes inside the repository.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import re
import subprocess
import sys
import tkinter as tk
import typing
import unittest

import mod_viewer as mv
import mod_viewer_browser as mv_browser
import mod_viewer_models as mv_models
import mod_viewer_refs as mv_refs
import mod_viewer_sessions as mv_sess

ROOT = Path(__file__).resolve().parent

LAYER_RANK: dict[str, int] = {
    "mod_viewer_models": 0,
    "mod_viewer_sessions": 1,
    "mod_viewer_refs": 1,
    "mod_viewer_browser": 1,
    "mod_viewer": 2,
}

L1_MIXIN_MODULES = (
    "mod_viewer_sessions",
    "mod_viewer_refs",
    "mod_viewer_browser",
)

NEW_MOD_VIEWER_MODULES = (
    "mod_viewer_models",
    "mod_viewer_sessions",
    "mod_viewer_refs",
    "mod_viewer_browser",
)

ALL_MOD_VIEWER_MODULES = tuple(LAYER_RANK)

MODEL_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "HERE",
    "FILE_DESCRIPTIONS",
    "MODE_NAV_GROUPS",
    "MODE_TITLES",
    "_fmt_val",
    "_norm",
)

# Exact per-class method ownership frozen from commit f099418 (26 + 26 + 19 + 19 = 90).
EXPECTED_SESSION_METHODS: frozenset[str] = frozenset({
    "_active_job_session", "_active_map_session", "_active_person_session",
    "_build_global_session_bundle", "_check_unapplied_drafts", "_commit_editor_sessions",
    "_confirm_discard_unsaved", "_confirm_global_action", "_ensure_sessions_for_batch",
    "_ensure_shared_item_skill_session", "_live_companion_bins", "_load_item_editor",
    "_load_job_editor", "_load_map_editor", "_load_person_editor", "_load_skill_editor",
    "_on_export_unified_romfs", "_on_save_all", "_reload_item_skill_editors",
    "_restore_editor_selections", "_snapshot_editor_selections", "_stage_editor_sessions",
    "_sync_global_action_buttons", "_sync_item_skill_views", "_sync_job_views",
    "_unsaved_editor_parts",
})

EXPECTED_REF_METHODS: frozenset[str] = frozenset({
    "_broadcast_ref_snapshot", "_can_fallback_to_browse", "_current_sessions_snapshot",
    "_ensure_ref_snapshot_for_inline", "_fallback_browse_from_target", "_get_ref_asset_resolver",
    "_notify_ref_index_changed", "_open_item_in_editor", "_open_job_in_editor",
    "_open_person_in_editor", "_open_skill_in_editor", "_poll_ref_worker",
    "_refresh_ref_index_after_batch_replace", "_refresh_views_after_batch_replace",
    "_reset_ref_runtime_state", "_run_debounced_ref_refresh", "_set_ref_building_ui",
    "_sync_ref_roots_and_assets", "ensure_fresh_guard_snapshot", "get_ref_index_manager",
    "notify_editor_data_changed", "open_batch_replace_dialog", "open_global_ref_query",
    "open_reference_target", "request_ref_index_build", "set_impact_mute",
})

EXPECTED_BROWSER_METHODS: frozenset[str] = frozenset({
    "_collect_row_diffs", "_describe_file", "_ensure_battle_titles", "_get_bin",
    "_on_detail_view_change", "_on_diff_loaded", "_on_entry_select", "_on_file_select",
    "_open_bin_file", "_open_diff_file", "_open_terrain_file", "_poll_worker",
    "_refresh_entry_tree", "_refresh_file_tree", "_reload", "_render_selected_entry",
    "_resolve_browse_bin_path", "_row_hint", "open_in_browser",
})

EXPECTED_HOST_METHODS: frozenset[str] = frozenset({
    "__init__", "_apply_appearance", "_bring_to_front", "_build_ui", "_cancel_after_id",
    "_clear_topmost", "_load_initial", "_on_close", "_on_mode_change", "_pick_mod",
    "_pick_vanilla", "_select_mode", "_setup_style", "_sync_nav_state", "_toggle_sidebar",
    "destroy", "set_mod_dir", "set_romfs_dir", "set_vanilla_dir",
})

# Exact 90 method names on ModViewerApp frozen from commit f099418.
EXPECTED_MOD_VIEWER_METHODS: frozenset[str] = (
    EXPECTED_SESSION_METHODS
    | EXPECTED_REF_METHODS
    | EXPECTED_BROWSER_METHODS
    | EXPECTED_HOST_METHODS
)

EDITOR_PREFIXES = ("item_config", "skill_config", "job_config", "person_config", "map_config")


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


def _collect_imported_names(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
    return names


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


class TestModViewerDagAndIsolation(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_MOD_VIEWER_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_MOD_VIEWER_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in mod_viewer subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in mod_viewer subsystem: {mutual_2}")

    def test_strict_layer_ordering_and_l1_direct_import_isolation(self) -> None:
        universe = set(LAYER_RANK)
        for mod, rank in sorted(LAYER_RANK.items()):
            deps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True) & universe
            for dep in sorted(deps):
                if dep == mod:
                    continue
                self.assertLess(
                    LAYER_RANK[dep], rank,
                    f"layer violation: {mod} (L{rank}) imports {dep} (L{LAYER_RANK[dep]})",
                )

        host_imps = _collect_imports(ROOT / "mod_viewer.py", include_type_checking=False)
        for req in NEW_MOD_VIEWER_MODULES:
            self.assertIn(req, host_imps, f"mod_viewer must import {req}")

        # P3-01: direct AST import checks across all L1 mixins (including function-local, TYPE_CHECKING, relative)
        for mod in L1_MIXIN_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            self.assertNotIn("mod_viewer", imps, f"{mod} must not import mod_viewer")
            siblings = set(L1_MIXIN_MODULES) - {mod}
            self.assertEqual(sorted(imps & siblings), [], f"{mod} must not import sibling mixins")
            self.assertNotIn("save_ui_settings", _collect_imported_names(ROOT / f"{mod}.py"))

        sess_imps = _collect_imports(ROOT / "mod_viewer_sessions.py", include_type_checking=True)
        for bad in (
            "mod_ui_theme", "item_config_ui", "skill_config_ui", "job_config_ui",
            "person_config_ui", "map_config_ui", "mod_merge_ui", "mod_ref_ui",
        ):
            self.assertNotIn(bad, sess_imps, f"mod_viewer_sessions must not directly import {bad}")
        for imp in sess_imps:
            self.assertFalse(imp.endswith("_ui") or "_ui_" in imp, f"mod_viewer_sessions must not import UI module {imp}")

        refs_imps = _collect_imports(ROOT / "mod_viewer_refs.py", include_type_checking=True)
        self.assertNotIn("mod_viewer_models", refs_imps, "mod_viewer_refs must not import mod_viewer_models")
        for imp in refs_imps:
            self.assertFalse(
                imp.startswith(EDITOR_PREFIXES) or imp.startswith("mod_merge"),
                f"mod_viewer_refs must not directly import {imp}",
            )

        browser_imps = _collect_imports(ROOT / "mod_viewer_browser.py", include_type_checking=True)
        for imp in browser_imps:
            self.assertFalse(
                imp.startswith(EDITOR_PREFIXES)
                or imp.startswith("mod_merge")
                or imp.startswith("mod_ref_")
                or imp == "mod_global_save",
                f"mod_viewer_browser must not directly import {imp}",
            )

    def test_l0_purity_and_here_path_consistency(self) -> None:
        # P2-01 & P3-01: mod_viewer_models.py allows only the 4 approved stdlib modules
        # and HERE = Path(__file__).resolve().parent, forbidding all other calls / I/O.
        l0_path = ROOT / "mod_viewer_models.py"
        l0_imps = _collect_imports(l0_path, include_type_checking=True)
        allowed_l0_imports = {"__future__", "json", "pathlib", "typing"}
        unexpected_l0 = sorted(l0_imps - allowed_l0_imports)
        self.assertEqual(
            unexpected_l0,
            [],
            f"mod_viewer_models.py must only import {sorted(allowed_l0_imports)} (including TYPE_CHECKING), found: {unexpected_l0}",
        )
        l0_tree = ast.parse(l0_path.read_text(encoding="utf-8"), filename=l0_path.name)
        rel_imports_l0 = [
            (node.lineno, node.level, node.module)
            for node in ast.walk(l0_tree)
            if isinstance(node, ast.ImportFrom) and node.level > 0
        ]
        self.assertEqual(rel_imports_l0, [], f"mod_viewer_models.py must not use relative imports: {rel_imports_l0}")

        here_nodes = [
            node for node in l0_tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "HERE"
        ]
        self.assertEqual(len(here_nodes), 1, "mod_viewer_models.py must define HERE exactly once at module level")
        expected_here_ast = ast.dump(
            ast.parse("HERE = Path(__file__).resolve().parent").body[0],
            include_attributes=False,
        )
        self.assertEqual(
            ast.dump(here_nodes[0], include_attributes=False),
            expected_here_ast,
            "HERE assignment must remain exactly Path(__file__).resolve().parent",
        )
        here_subtree = set(ast.walk(here_nodes[0]))
        allowed_name_calls = {"isinstance", "str", "round", "_norm"}
        allowed_attr_calls = {("json", "dumps")}
        for node in ast.walk(l0_tree):
            if isinstance(node, ast.Call) and node not in here_subtree:
                if isinstance(node.func, ast.Name):
                    self.assertIn(
                        node.func.id,
                        allowed_name_calls,
                        f"Disallowed call in mod_viewer_models: {node.func.id} (L{node.lineno})",
                    )
                elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    pair = (node.func.value.id, node.func.attr)
                    self.assertIn(
                        pair,
                        allowed_attr_calls,
                        f"Disallowed attribute call in mod_viewer_models: {pair[0]}.{pair[1]} (L{node.lineno})",
                    )
                else:
                    self.fail(
                        f"Disallowed call in mod_viewer_models (L{node.lineno}): {ast.dump(node, include_attributes=False)}"
                    )

        self.assertEqual(mv_models.HERE, Path(mv.__file__).resolve().parent)
        self.assertIs(mv.HERE, mv_models.HERE)

        prod_stems = sorted(
            p.stem for p in ROOT.glob("*.py")
            if not p.name.startswith("test_") and not p.name.startswith("build_") and p.stem != "mod_viewer_models"
        )
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import mod_viewer_models; "
                    f"bad = [m for m in ('tkinter', *{prod_stems!r}) if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class TestModViewerPartitionsMroAndTypeHints(unittest.TestCase):
    def test_mro_partition_staticmethods_version_and_all_type_hints(self) -> None:
        self.assertEqual(
            mv.ModViewerApp.__mro__[:5],
            (
                mv.ModViewerApp,
                mv_sess.ModViewerSessionsMixin,
                mv_refs.ModViewerRefsMixin,
                mv_browser.ModViewerBrowserMixin,
                tk.Tk,
            ),
        )

        specs = (
            (mv_sess.ModViewerSessionsMixin, 26, EXPECTED_SESSION_METHODS),
            (mv_refs.ModViewerRefsMixin, 26, EXPECTED_REF_METHODS),
            (mv_browser.ModViewerBrowserMixin, 19, EXPECTED_BROWSER_METHODS),
            (mv.ModViewerApp, 19, EXPECTED_HOST_METHODS),
        )
        seen: dict[str, str] = {}
        static_methods: list[str] = []
        total = 0
        for cls, expected_cnt, expected_methods in specs:
            dmethods = _direct_methods(cls)
            self.assertEqual(len(dmethods), expected_cnt, f"{cls.__name__}: {sorted(dmethods)}")
            self.assertSetEqual(set(dmethods), set(expected_methods), f"{cls.__name__} method ownership mismatch")
            self.assertEqual(_direct_properties(cls), {}, f"{cls.__name__} must not define properties")
            total += len(dmethods)
            for name, raw_obj in dmethods.items():
                self.assertNotIn(name, seen, f"Duplicate method {name} in {cls.__name__} and {seen.get(name)}")
                seen[name] = cls.__name__
                if cls is not mv.ModViewerApp:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                if isinstance(raw_obj, staticmethod):
                    static_methods.append(name)

        self.assertEqual(total, 90)
        self.assertSetEqual(set(seen), set(EXPECTED_MOD_VIEWER_METHODS))
        self.assertEqual(static_methods, ["_row_hint"])
        self.assertIsInstance(inspect.getattr_static(mv_browser.ModViewerBrowserMixin, "_row_hint"), staticmethod)
        self.assertIsInstance(inspect.getattr_static(mv.ModViewerApp, "_row_hint"), staticmethod)

        # P3-02: Verify runtime type-hint resolution for all 90 methods and 4 top-level functions.
        for name in sorted(EXPECTED_MOD_VIEWER_METHODS):
            with self.subTest(method=name):
                raw = inspect.getattr_static(mv.ModViewerApp, name)
                fn_obj = raw.__func__ if isinstance(raw, (staticmethod, classmethod)) else raw
                typing.get_type_hints(fn_obj)

        for fn_obj in (mv._short_path, mv_models._fmt_val, mv_models._norm, mv.main):
            typing.get_type_hints(fn_obj)

        # P3-02 & release-mod.yml version regex contract
        self.assertTrue(hasattr(mv, "_INIT_UI_SETTINGS"))
        self.assertTrue(hasattr(mv, "PALETTE"))
        for mod_obj in (mv_models, mv_sess, mv_refs, mv_browser):
            self.assertFalse(hasattr(mod_obj, "_INIT_UI_SETTINGS"), mod_obj.__name__)
            self.assertFalse(hasattr(mod_obj, "PALETTE"), mod_obj.__name__)

        src = (ROOT / "mod_viewer.py").read_text(encoding="utf-8")
        m_ver = re.search(r'__version__ = "(.+?)"', src)
        self.assertIsNotNone(m_ver)
        self.assertEqual(m_ver.group(1), mv.__version__)


class TestModViewerFacadeAndMonkeypatchSafety(unittest.TestCase):
    def test_facade_reexports_and_external_attributes(self) -> None:
        self.assertEqual(len(MODEL_REEXPORT_SYMBOLS), 6)
        for sym in MODEL_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(mv, sym), f"mod_viewer missing {sym}")
            self.assertIs(getattr(mv, sym), getattr(mv_models, sym), f"mod_viewer.{sym} diverged")

        for sym in (
            "PALETTE", "THEMES", "apply_mod_theme", "save_ui_settings",
            "mp", "BatchReplaceDialog", "GlobalRefWindow", "messagebox", "filedialog",
        ):
            self.assertTrue(hasattr(mv, sym), f"mod_viewer missing facade attribute {sym}")

    def test_save_ui_settings_exclusively_in_mod_viewer_and_dialog_identity(self) -> None:
        for mod in NEW_MOD_VIEWER_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.assertNotEqual(node.id, "save_ui_settings", f"{mod} must not reference save_ui_settings")
                elif isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "save_ui_settings", f"{mod} must not reference save_ui_settings")
            self.assertNotIn("save_ui_settings", _collect_imported_names(ROOT / f"{mod}.py"))

        for mod_obj in (mv_sess, mv_refs, mv_browser):
            self.assertIs(mv.messagebox, mod_obj.messagebox, mod_obj.__name__)
        self.assertIs(mv.filedialog, mv_sess.filedialog)

        forbidden_from_tk = {
            "tkinter.messagebox",
            "tkinter.filedialog",
            "tkinter.colorchooser",
            "tkinter.simpledialog",
        }
        watched_mods = {"gamedata_bin", "msbt", "mod_global_save", "mod_ref_replace", "mod_project", "os", "shutil"}
        bad: list[tuple[str, int, str]] = []
        for mod in ALL_MOD_VIEWER_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module in forbidden_from_tk or node.module.split(".")[0] in watched_mods:
                        bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Disallowed from-imports breaking monkeypatching: {bad}")


class TestModViewerCiWorkflowLists(unittest.TestCase):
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
        for mod in NEW_MOD_VIEWER_MODULES:
            self.assertIn(mod, checks_mods, f"checks.yml missing {mod}")
        self.assertIn("test_mod_viewer_architecture", checks_text)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 88, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) mismatch")
            for mod in NEW_MOD_VIEWER_MODULES:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]))


if __name__ == "__main__":
    unittest.main()
