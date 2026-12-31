"""Repo-wide architecture, zero-cycle, decoupling, and CI-gate guards (Phase 4).

Contains zero real game data and zero Tkinter imports; safe to run on clean CI checkouts.
"""
from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import typing
import unittest

import gamedata_bin as gb
import item_config as ic
import mod_session_base as msb
import person_config as pc
import skill_config as skc

ROOT = Path(__file__).resolve().parent


def _prod_stems() -> set[str]:
    return {
        p.stem
        for p in ROOT.glob("*.py")
        if not p.name.startswith("test_") and not p.name.startswith("build_")
    }


def _extract_imports(py_path: Path, *, top_level_only: bool) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    nodes = tree.body if top_level_only else ast.walk(tree)
    found: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def _find_sccs(graph: dict[str, list[str]]) -> list[list[str]]:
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
        for w in graph.get(v, []):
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


class TestRepoZeroCyclesAndDecoupling(unittest.TestCase):
    def test_entire_repository_has_zero_cycles_and_no_core_to_mod_tool(self) -> None:
        prod = _prod_stems()
        top_graph: dict[str, list[str]] = {}
        all_graph: dict[str, list[str]] = {}
        core_to_mod_tool: list[str] = []

        for stem in sorted(prod):
            py_path = ROOT / f"{stem}.py"
            top_imps = (_extract_imports(py_path, top_level_only=True) & prod) - {stem}
            all_imps = (_extract_imports(py_path, top_level_only=False) & prod) - {stem}
            top_graph[stem] = sorted(top_imps)
            all_graph[stem] = sorted(all_imps)
            if stem != "mod_tool" and "mod_tool" in all_imps:
                core_to_mod_tool.append(stem)

        mutual_2 = sorted(
            [a, b]
            for a, bs in all_graph.items()
            for b in bs
            if a < b and a in all_graph.get(b, [])
        )
        self.assertEqual(_find_sccs(top_graph), [], "Top-level SCCs remain")
        self.assertEqual(_find_sccs(all_graph), [], "Full-AST SCCs remain")
        self.assertEqual(mutual_2, [], "Mutual 2-cycles remain")
        self.assertEqual(core_to_mod_tool, [], f"Modules importing mod_tool: {core_to_mod_tool}")

    def test_mod_ref_index_isolated_from_editors_guard_and_tk(self) -> None:
        imps = _extract_imports(ROOT / "mod_ref_index.py", top_level_only=False)
        for forbidden in ("person_config", "mod_ref_guard", "tkinter", "item_config", "skill_config"):
            self.assertNotIn(forbidden, imps, f"mod_ref_index must not import {forbidden}")

        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import mod_ref_index; "
                    "bad = [m for m in ('person_config', 'mod_ref_guard', 'tkinter') if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_skill_config_does_not_import_item_config(self) -> None:
        imps = _extract_imports(ROOT / "skill_config.py", top_level_only=False)
        self.assertNotIn("item_config", imps)

    def test_runtime_type_hints_and_mixin_relationship(self) -> None:
        self.assertTrue(issubclass(ic.ItemConfigSession, skc.SkillSessionMixin))
        self.assertIs(typing.get_type_hints(skc._build_skill_ref_index)["session"], skc._SkillRefSessionLike)
        self.assertIs(typing.get_type_hints(skc.find_skill_references)["session"], skc._SkillRefSessionLike)

        proto_hints = typing.get_type_hints(skc._SkillRefSessionLike)
        expected_attrs = {
            "mod_gd",
            "cur_bf",
            "cur_legion_bf",
            "cur_skill_bf",
            "_person_rows",
            "_person_msgs",
            "_skill_ref_cache",
            "_skill_ref_cache_rev",
        }
        self.assertTrue(expected_attrs.issubset(proto_hints), sorted(expected_attrs - set(proto_hints)))
        for method_name in (
            "items_table",
            "legion_table",
            "skill_table",
            "skill_blessing_table",
            "item_name",
            "legion_name",
            "skill_name",
            "skill_msg_text",
        ):
            self.assertTrue(callable(getattr(skc._SkillRefSessionLike, method_name, None)), method_name)
            self.assertTrue(callable(getattr(ic.ItemConfigSession, method_name, None)), method_name)

        # Ensure shared asset-resolution helpers resolve their runtime annotations cleanly.
        self.assertIn("return", typing.get_type_hints(msb.pick_primary_asset_rule))
        self.assertEqual(typing.get_type_hints(msb.resolve_person_fids)["return"], dict[str, str])

    def test_skill_ref_session_protocol_is_sufficient_at_runtime(self) -> None:
        row_item = gb.Row(
            key="IID_T", idx=0, kind_flag=0, sub_flag=0, excel_row=1, extra_q3=0,
            values={"使用スキル": "SID_TEST"}, in_sheet_tbl=0,
        )
        item_tbl = gb.Table(name="アイテム", version=1, kind=1, row_size=0, fields=[], rows=[row_item], groups=[])

        class _MinimalSkillRefSession:
            mod_gd = None
            cur_bf = None
            cur_legion_bf = None
            cur_skill_bf = None
            _person_rows: dict[str, object] = {}
            _person_msgs: dict[str, str] = {}
            _skill_ref_cache: dict[str, dict[str, list[tuple[str, str]]]] = {}
            _skill_ref_cache_rev = None

            def items_table(self) -> gb.Table | None:
                return item_tbl

            def legion_table(self) -> gb.Table | None:
                return None

            def skill_table(self) -> gb.Table | None:
                return None

            def skill_blessing_table(self) -> gb.Table | None:
                return None

            def item_name(self, iid: str) -> str:
                return "测试道具" if iid == "IID_T" else iid

            def legion_name(self, lid: str) -> str:
                return lid

            def skill_name(self, sid: str) -> str:
                return sid

            def skill_msg_text(self, label: str) -> str:
                return label

        fake = _MinimalSkillRefSession()
        idx = skc._build_skill_ref_index(fake)
        self.assertIn("SID_TEST", idx)
        refs = skc.find_skill_references(fake, "SID_TEST")
        self.assertEqual(refs["items"], ["测试道具 (IID_T) [使用战技]"])
        self.assertEqual(refs["legions"], [])
        self.assertEqual(refs["persons"], [])
        self.assertEqual(refs["skills"], [])
        self.assertEqual(refs["blessings"], [])


class TestResolvePersonFidsSynthetic(unittest.TestCase):
    @staticmethod
    def _gb_row(key: str, values: dict) -> gb.Row:
        return gb.Row(key=key, idx=0, kind_flag=0, sub_flag=0, excel_row=1, extra_q3=0, values=values, in_sheet_tbl=0)

    def test_direct_flags_reuse_cycle_prefix_and_priority(self) -> None:
        persons = [
            self._gb_row("PID_HERO", {"アセットフラグ": "AID_HERO, AID_ALT", "アセット流用": ""}),
            self._gb_row("PID_CLONE", {"アセットフラグ": "", "アセット流用": "PID_BASE"}),
            self._gb_row("PID_BASE", {"アセットフラグ": "AID_BASE", "アセット流用": "PID_LOOP_A"}),
            # Intentional cycle in アセット流用 must terminate without looping.
            self._gb_row("PID_LOOP_A", {"アセットフラグ": "", "アセット流用": "PID_LOOP_B"}),
            self._gb_row("PID_LOOP_B", {"アセットフラグ": "AID_LOOP", "アセット流用": "PID_LOOP_A"}),
            self._gb_row("PID_NONE", {"アセットフラグ": "", "アセット流用": ""}),
        ]
        rules = [
            # Lower-priority JID/avoid rule appears first.
            self._gb_row("R0", {"条件": [["PID_HERO", "JID_KNIGHT"]], "容姿": "FID_WRONG"}),
            self._gb_row("R1", {"条件": [["AID_HERO", "3部"]], "容姿": "FID_PART3"}),
            self._gb_row("R2", {"条件": [["AID_HERO"]], "容姿": "HeroMain"}),  # normalized to FID_HeroMain
            self._gb_row("R3", {"条件": [["AID_BASE"]], "容姿": "FID_BASE_APP"}),
            self._gb_row("R4", {"条件": [["AID_LOOP"]], "容姿": "FID_LOOP_APP"}),
        ]
        appearances = [
            SimpleNamespace(key="FID_HeroMain", values={}),
            SimpleNamespace(key="FID_BASE_APP", values={}),
            SimpleNamespace(key="FID_LOOP_APP", values={}),
        ]

        expected = {
            "PID_HERO": "FID_HeroMain",
            "PID_CLONE": "FID_BASE_APP",
            "PID_BASE": "FID_BASE_APP",
            "PID_LOOP_A": "FID_LOOP_APP",
            "PID_LOOP_B": "FID_LOOP_APP",
        }
        got_msb = msb.resolve_person_fids(persons, rules, appearances)
        got_pc = pc.PersonConfigSession.resolve_fids(persons, rules, appearances)
        self.assertEqual(got_msb, expected)
        self.assertEqual(got_pc, expected)


class TestChecksWorkflowTestGate(unittest.TestCase):
    def test_checks_yml_runs_zero_game_data_guard_tests(self) -> None:
        text = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        self.assertIn("python -m unittest", text)
        for mod in ("test_fefw_schema", "test_mod_merge_architecture", "test_repo_architecture", "test_job_config_architecture", "test_person_config_architecture", "test_item_config_architecture", "test_skill_config_architecture", "test_mod_viewer_architecture"):
            self.assertIn(mod, text, f"checks.yml missing guard test: {mod}")


if __name__ == "__main__":
    unittest.main()
