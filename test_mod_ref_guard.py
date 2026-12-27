"""Phase 2 integration tests. All output lives under temporary roots."""
from __future__ import annotations

import ast
import copy
from collections import Counter
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import mod_global_save as save
import mod_ref_guard as guard
import mod_ref_index as idx
import msbt
import person_config as pc

ROOT = Path(__file__).resolve().parent
GD = ROOT / "GameData"
WOOD = "IID_木製の剣"
GLID = "GLID_弓盗賊"
RANGE = "RID_範囲２"
LEARN = "LID_汎用"
STAGE = "Dispos/SC11_07.bin"


def put(root, filename, bf):
    path = root / "GameData" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gb.write_bin(bf))
    return path


def first_owner(snapshot, kind, token):
    return snapshot.template_users[guard.template_key(kind, token)][0].row_key


class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manager = idx.GlobalRefIndexManager(ROOT)
        cls.snap = guard.ensure_fresh_guard_snapshot(cls.manager)
        cls.items = ic.ItemConfigSession(ROOT, None)
        cls.people = pc.PersonConfigSession(ROOT)
        cls.jobs = jc.JobConfigSession(ROOT, None)

    def test_real_anchors(self):
        s = self.snap
        self.assertEqual([x.file_rel for x in s.skipped_files if not x.known_non_table], [])
        self.assertIn("Gmap/Data.bin", [x.file_rel for x in s.skipped_files if x.known_non_table])
        self.assertEqual({a.template_key.template_id: (a.total_users, len(a.other_users), a.fork_supported)
                          for a in guard.analyze_shared_templates(s, WOOD)},
                         {"MIID_WoodSword": (11, 10, True), "MIID_H_WoodSword1": (7, 6, True),
                          "AID_木製の剣": (11, 10, False)})
        for token, count in (("MSID_FrozenSong", 19), ("MPID_Hellsoldier", 434), ("騎兵", 24),
                             ("飛兵", 16), ("魔道", 13), ("攻勢", 9),
                             ("無し", 53), ("RID_デフォルト騎馬", 13), (GLID, 33),
                             ("PID_セオドラ", 21), ("AID_モブ", 1539)):
            matches = [v for k, v in s.template_users.items() if k.template_id == token]
            self.assertEqual([len(v) for v in matches], [count], token)
        shared_support = sorted(k.template_id for k, v in s.template_users.items()
                                if k.kind == "job_support" and k.template_id != "無し" and len(v) > 1)
        all_support = {k.template_id for k, v in s.template_users.items() if k.kind == "job_support"}
        self.assertEqual(len(all_support), 8)
        self.assertEqual(shared_support, sorted(["騎兵", "飛兵", "魔道", "攻勢", "援護", "防衛", "連携"]))
        ride_none_key = guard.template_key("job_ride", "RID_無し")
        if ride_none_key in s.template_users and len(s.template_users[ride_none_key]) >= 2:
            ride_none_owner = first_owner(s, "job_ride", "RID_無し")
            ride_none_alert = guard.analyze_shared_templates(s, ride_none_owner, template_key=ride_none_key)[0]
            self.assertFalse(ride_none_alert.fork_supported)
            self.assertEqual(ride_none_alert.fork_blocked_reason, "只读占位组")
        for field, counts in (("名前", (518, 1608)), ("ヘルプ", (490, 1390))):
            # Some labels have additional DLC users. The anchor is for Skill.bin alone.
            sizes = [sum(e.file_rel == "Skill.bin" and e.field == field for e in v)
                     for k, v in s.template_users.items() if k.kind == "msbt_label" and k.table == "スキル"]
            sizes = [n for n in sizes if n > 1]
            self.assertEqual((len(sizes), sum(sizes)), counts)
        self.assertEqual(len(s.glid_to_pids[GLID]), 33)
        self.assertIn(s.glid_to_pid[GLID], s.glid_to_pids[GLID])
        key = guard.template_key("person_learnset", LEARN)
        owners = {e.row_key for e in s.template_users[key]}
        self.assertEqual(len(owners), 2175)
        self.assertEqual(Counter(len(r.values["技能習得"]) == 1 for r in self.people.person_table().rows
                                 if r.key in owners), {True: 1799, False: 376})
        self.assertFalse(any(e.field == "技能習得" for e in s._refs_by_target.get(LEARN, ())))
        hits = s.template_users[guard.template_key("skill_range", RANGE)]
        self.assertEqual(Counter(e.field for e in hits), {"効果範囲": 29, "表示範囲": 21})
        self.assertEqual(len({h.row_key for h in hits}), 29)
        for token in ("無し", "騎兵"):
            key = guard.template_key("job_support", token)
            owner = first_owner(s, "job_support", token)
            self.assertEqual(guard.analyze_shared_templates(s, owner, template_key=key)[0].fork_supported,
                             token != "無し")
            self.assertFalse(guard.analyze_shared_templates(s, "JID_UNKNOWN", template_key=key)[0].fork_supported)

    def test_synthetic_templates(self):
        def fragment(file, name, values):
            rows = [SimpleNamespace(key=k, values=v) for k, v in values.items()]
            table = SimpleNamespace(name=name, kind=1, rows=rows)
            return idx._extract_bin_fragment(file, SimpleNamespace(tables=[table]), "memory", None)
        frags = [
            fragment("Item.bin", "アイテム", {k: {"抽選グループ": "宝"} for k in ("IID_A","IID_B")}),
            fragment("Skill.bin", "スキル", {"SID_X": {"表示範囲":"RID_X","効果範囲":"RID_X"}}),
            fragment("Job.bin", "兵種", {"JID_X": {"乗り物":"RID_X"}}),
            fragment("Person.bin", "個人", {"PID_A": {}, "PID_B": {}, "PID_C": {}}),
            fragment("AssetTable.bin", "アセットテーブル",
                     {p: {"条件": [[p]], "容姿": "ab" if p != "PID_C" else "c"}
                      for p in ("PID_A", "PID_B", "PID_C")}),
            fragment("AssetTable.bin", "容姿情報", {"FID_ab":{"フェイス":"same_1"}, "FID_c":{"フェイス":"same_2"}}),
            fragment("Subquest.bin", "サブクエスト", {"A":{"支援効果":"騎兵"}, "B":{"説明":"騎兵"}}),
        ]
        data = idx._aggregate_templates(dict(enumerate(frags)))
        self.assertEqual({k.kind:len(v) for k,v in data.items() if k.template_id != "FID_c"},
                         {"item_lottery":2, "skill_range":2, "job_ride":1, "appearance_fid":2,
                          "spine_prefix":3, "job_support":1})

    def test_impact_matrix(self):
        s = copy.copy(self.snap)
        s._refs_by_target = {}
        report = guard.build_modify_impact_report
        self.assertFalse(report(s, WOOD, ["値段"]).impacted_hits)
        self.assertFalse(report(self.snap, WOOD).impacted_hits)
        for fields in (["値段"], ["名前"], ["抽選グループ"]):
            r = report(self.snap, WOOD, fields)
            self.assertTrue(r.impacted_hits and r.can_mute and not r.shared_alerts)
        r = report(self.snap, WOOD, changed_text_fields=["名前"])
        self.assertTrue(r.is_shared_mutation)
        self.assertFalse(r.can_mute)
        self.assertEqual([a.field for a in r.shared_alerts], ["名前"])
        for kind, token in (("skill_range", RANGE), ("person_learnset", LEARN),
                            ("job_support","騎兵"), ("person_growth_list", GLID)):
            r = report(s, "", template_keys=[guard.template_key(kind, token)])
            self.assertFalse(r.can_mute)
            if token == RANGE:
                self.assertEqual((r.summary_counts["fields"], r.summary_counts["objects"]), (50, 29))
        with self.assertRaises(ValueError):
            report(s, "", template_keys=[guard.template_key("job_support", "無し")])
        # Private single-user template edit should not emit self as impacted hit.
        priv_key = guard.TemplateKey("person_growth_list", "Growth.bin", "成長リスト", "GLID_PRIVATE_TEST")
        priv_snap = copy.copy(self.snap)
        priv_snap.template_users = {
            priv_key: (idx._RawRefEdge("GLID_PRIVATE_TEST", "memory", "Person.bin", "個人", "", "PID_PRIV", 0, "成長リスト", "GLID_PRIVATE_TEST"),),
        }
        priv_snap.owner_templates = {"PID_PRIV": frozenset({priv_key})}
        priv_report = report(priv_snap, "PID_PRIV", template_keys=[priv_key])
        self.assertFalse(priv_report.impacted_hits)
        self.assertFalse(priv_report.is_shared_mutation)

    def test_zero_tk_imports_and_signatures(self):
        import inspect
        tree = ast.parse((ROOT / "mod_ref_guard.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("tkinter"), alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("tkinter"), node.module)
        sig = inspect.signature(jc.JobConfigSession.delete_added_support_group)
        self.assertEqual(list(sig.parameters.keys()), ["self", "group_name"])
        self.assertEqual(str(sig), "(self, group_name: 'str') -> 'None'")

    def test_asset_rule_only_edit_does_not_flag_aid_mob(self):
        ps = guard.working_copy(self.people)
        trial = guard.working_copy(ps)
        mob_key = guard.TemplateKey("asset_flag", "AssetTable.bin", "アセット情報", "AID_モブ")
        mob_owner = self.snap.template_users[mob_key][0].row_key
        rule_tbl = trial.asset_rules_table()
        target_rule = next((r for r in rule_tbl.rows if r.values.get("条件") and any(mob_owner in cl for cl in r.values["条件"])), None)
        if target_rule is not None:
            target_rule.values["肌カラー"] = (int(target_rule.values.get("肌カラー", 0)) + 1) & 0xFFFFFFFF
            trial.dirty_bins["asset"] = True
            rep = guard.edit_report(self.snap, ps, trial, mob_owner)
            self.assertFalse(any(a.template_key.template_id == "AID_モブ" for a in rep.shared_alerts))

    def test_multi_key_msbt_fork_only_changed_shared(self):
        t = guard.working_copy(self.items)
        row, doc, _ = guard._entity(t, WOOD)
        old_name_key = row.values["名前"]
        old_help_key = row.values["ヘルプ"]
        old_name_raw = doc.txt_entries[doc.labels[old_name_key]]
        old_help_raw = doc.txt_entries[doc.labels[old_help_key]]
        # Change only 名前, keep ヘルプ untouched -> only 名前 should be forked.
        trial = guard.working_copy(t)
        trial.update_item_row(row.idx, {}, name_zh="仅改名称测试")
        rep = guard.edit_report(self.snap, t, trial, WOOD)
        self.assertEqual([a.field for a in rep.shared_alerts], ["名前"])
        guard.isolate_edits(t, trial, rep)
        after_row = guard._entity(trial, WOOD)[0]
        self.assertNotEqual(after_row.values["名前"], old_name_key)
        self.assertEqual(after_row.values["ヘルプ"], old_help_key)
        self.assertEqual(trial.item_msg_doc.txt_entries[trial.item_msg_doc.labels[old_name_key]], old_name_raw)
        self.assertEqual(trial.item_msg_doc.txt_entries[trial.item_msg_doc.labels[old_help_key]], old_help_raw)
        # Change BOTH 名前 and ヘルプ -> both forked cleanly, then inject failure on 2nd key.
        trial2 = guard.working_copy(t)
        trial2.update_item_row(row.idx, {}, name_zh="双改名称", help_zh="双改说明")
        rep2 = guard.edit_report(self.snap, t, trial2, WOOD)
        self.assertEqual(sorted(a.field for a in rep2.shared_alerts), ["ヘルプ", "名前"])
        orig_fork = trial2.fork_item_text_label
        calls = {"n": 0}
        def fail_second(owner, field="名前", **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("injected 2nd key failure")
            return orig_fork(owner, field, **kw)
        raw_before = t.item_msg_doc.to_bytes()
        dirty_before = (t._item_dirty, t._msg_dirty)
        with patch.object(trial2, "fork_item_text_label", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "injected 2nd key failure"):
                guard.fork_and_apply(t, lambda x: guard.isolate_edits(t, trial2, rep2))
        self.assertEqual(t.item_msg_doc.to_bytes(), raw_before)
        self.assertEqual((t._item_dirty, t._msg_dirty), dirty_before)
        self.assertEqual(guard._entity(t, WOOD)[0].values["名前"], old_name_key)

    def test_runtime_direct_entry_points_guarded(self):
        import mod_ref_ui as ui
        # Job support delta/copy/revert guarded and cancel leaves template untouched
        js = guard.working_copy(self.jobs)
        owner = first_owner(self.snap, "job_support", "騎兵")
        orig_body = copy.deepcopy(guard.template_body(js, guard.template_key("job_support", "騎兵")))
        host = SimpleNamespace(_mute_normal_impact_preview=False, notify_editor_data_changed=lambda: None,
                               ensure_fresh_guard_snapshot=lambda **kw: self.snap,
                               set_impact_mute=lambda v: None)
        editor = SimpleNamespace(impact_guard_host=host, session=js)
        with patch.object(ui, "ImpactPreviewDialog") as dlg:
            dlg.return_value.show.return_value = ui.GuardDecision("cancel")
            self.assertIsNone(ui.guarded_edit(
                editor, owner, lambda t: t.apply_support_group_delta("騎兵", 1, include_lv0=False),
                template=guard.template_key("job_support", "騎兵")))
            self.assertIsNone(ui.guarded_edit(
                editor, owner, lambda t: t.copy_support_group_values("騎兵", "飛兵"),
                template=guard.template_key("job_support", "騎兵")))
            dlg.assert_called()
            self.assertFalse(dlg.call_args.args[1].can_mute)
        self.assertEqual(guard.template_body(js, guard.template_key("job_support", "騎兵")), orig_body)
        # Skill range edit guarded and cancel leaves template untouched
        iss = guard.working_copy(self.items)
        range_key = guard.template_key("skill_range", RANGE)
        orig_range = copy.deepcopy(guard.template_body(iss, range_key))
        editor_sk = SimpleNamespace(impact_guard_host=host, session=iss)
        with patch.object(ui, "ImpactPreviewDialog") as dlg:
            dlg.return_value.show.return_value = ui.GuardDecision("cancel")
            grp = next(g for g in iss.skill_range_table().groups if g.name == RANGE)
            def mutate_range(t):
                tg = next(g for g in t.skill_range_table().groups if g.name == RANGE)
                tg.rows[0].values["攻撃"] = 1 if not tg.rows[0].values.get("攻撃") else 0
            self.assertIsNone(ui.guarded_edit(editor_sk, "", mutate_range, template=range_key))
            dlg.assert_called_once()
            self.assertFalse(dlg.call_args.args[1].can_mute)
        self.assertEqual(guard.template_body(iss, range_key), orig_range)

    def test_delete_matrix(self):
        for target in ("IID_NEW", "SID_NEW", "PID_NEW","騎兵"):
            for managed, readonly in ((False,False),(True,False),(False,True),(True,True)):
                support = target == "騎兵"
                s = copy.copy(self.snap)
                hits = tuple(idx._RawRefEdge(target, "memory", f, t, "", "Other", 1, "支援効果", target)
                             for f,t,active in (("Job.bin","兵種",managed),("Subquest.bin","サブクエスト",readonly)) if active)
                s.template_users = {guard.template_key("job_support",target):hits}
                s._refs_by_target = {target:hits}
                r = guard.check_delete_dependencies(s, target, support=support)
                self.assertEqual((bool(r.managed_blockers), bool(r.readonly_warnings)), (managed,readonly))
                if managed or readonly:
                    with self.assertRaises(ValueError):
                        r.require_allowed()
                if managed:
                    with self.assertRaises(ValueError):
                        r.require_allowed(True)
                else:
                    r.require_allowed(True)
        for method, arg in ((self.items.delete_added_item_row,0),(self.items.delete_added_skill_row,0),
                            (self.people.delete_added_person,"PID_カイ"),(self.jobs.delete_added_support_group,"騎兵")):
            with self.assertRaises(ValueError):
                method(arg)
        own = idx._RawRefEdge("PID_X","memory","Person.bin","個人","","PID_X",0,"個人","PID_X")
        s._refs_by_target = {"PID_X": (own,)}
        guard.check_delete_dependencies(s, "PID_X").require_allowed()

    def test_freshness_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gd = root / "GameData"
            gd.mkdir()
            ms = mc.MapConfigSession(ROOT, root)
            mgr = idx.GlobalRefIndexManager(ROOT, root, session_provider=lambda: idx.LoadedSessionsSnapshot(map_session=ms))
            snap = guard.ensure_fresh_guard_snapshot(mgr)
            stage = ms.stage_by_id("SC11_07")
            ms.dispos_groups(stage)[0].rows[0].values["アイテム１"] = "IID_FRESH"
            ms.mark_bin_dirty(STAGE)
            with self.assertRaises(ValueError):
                guard.ensure_fresh_guard_snapshot(mgr, expected=snap)
            snap = guard.ensure_fresh_guard_snapshot(mgr)
            self.assertTrue(guard.check_delete_dependencies(snap,"IID_FRESH").managed_blockers)
            (gd/"Subquest.bin").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                guard.ensure_fresh_guard_snapshot(mgr, expected=snap)
            unknown = guard.check_delete_dependencies(guard.ensure_fresh_guard_snapshot(mgr), "IID_NONE")
            self.assertTrue(unknown.unknown)
            with self.assertRaises(ValueError):
                unknown.require_allowed()
            (gd/"Job.bin").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Job.bin"):
                guard.ensure_fresh_guard_snapshot(mgr)
            with self.assertRaises(ValueError):
                guard.check_delete_dependencies(None, WOOD)

    def test_performance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"GameData").mkdir()
            mgr = idx.GlobalRefIndexManager(ROOT, root)
            s = guard.ensure_fresh_guard_snapshot(mgr)
            before = mgr.file_parse_count
            start = time.perf_counter()
            with patch.object(mgr, "refresh", side_effect=AssertionError("unexpected refresh")):
                for owner in (WOOD, "PID_カイ", "JID_軽騎兵"):
                    guard.analyze_shared_templates(s, owner)
                self.assertIs(guard.ensure_fresh_guard_snapshot(mgr), s)
            hot = (time.perf_counter()-start)*1000
            self.assertEqual(before, mgr.file_parse_count)
            put(root, "Job.bin", self.jobs.cur_job)
            new = guard.ensure_fresh_guard_snapshot(mgr)
            self.assertEqual(mgr.file_parse_count-before, 1)
            print(f"cold={s.stats.last_build_ms:.1f}ms hot={hot:.1f}ms delta={new.stats.last_refresh_ms:.1f}ms "
                  f"parses={before}/0/1 selection_full_scans=0")

    def test_msbt_roundtrip(self):
        for session,kind,token in ((self.items,"item","MIID_WoodSword"),(self.items,"skill","MSID_FrozenSong"),
                                  (self.people,"person","MPID_Hellsoldier")):
            t = guard.working_copy(session)
            owner, other = getattr(t, f"find_shared_{kind}_text_users")(token)[:2]
            row, doc, _ = guard._entity(t,owner)
            raw = doc.txt_entries[doc.labels[token]]
            fork = getattr(t, f"fork_{kind}_text_label")
            label = fork(owner)
            self.assertNotEqual(label, token)
            self.assertEqual(doc.txt_entries[doc.labels[label]], raw)
            self.assertEqual(guard._entity(t,other)[0].values["名前"], token)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"text.msbt.zst"
                msbt.save_doc(doc,str(path))
                d = msbt.load_doc(str(path))
                self.assertEqual(d.txt_entries[d.labels[token]], raw)
                self.assertEqual(d.txt_entries[d.labels[label]], raw)
                self.assertEqual(d.to_bytes(), msbt.load_doc_bytes(d.to_bytes()).to_bytes())
                bf = t.cur_bins["person"] if kind=="person" else t.cur_bf if kind=="item" else t.cur_skill_bf
                table = {"person":"個人","item":"アイテム","skill":"スキル"}[kind]
                reread = gb.read_bin(put(Path(tmp),kind+".bin",bf))
                self.assertEqual(next(r.values["名前"] for r in reread.table(table).rows if r.key==owner), label)

    def test_segments_and_failure_rollback(self):
        t = guard.working_copy(self.items)
        row,doc,_ = guard._entity(t,WOOD)
        key = row.values["ヘルプ"]
        doc.set_segments(key, ["字面{0} / ",0,"\n第二行"])
        doc.set_text(key+"_Custom1","占用")
        raw = doc.to_bytes()
        def fail(trial):
            trial.fork_item_text_label(WOOD, "名前")
            trial.fork_item_text_label(WOOD, "ヘルプ")
            raise ValueError("第二键失败")
        with self.assertRaises(ValueError):
            guard.fork_and_apply(t,fail)
        self.assertEqual(raw,doc.to_bytes())
        self.assertFalse(t._item_dirty or t._msg_dirty)
        with self.assertRaises(ValueError):
            guard.fork_and_apply(t,lambda x:x.update_item_row(row.idx, {"値段":"bad"}))
        label=t.fork_item_text_label(WOOD,"ヘルプ",initial_text="字面{0} / {0}\n改")
        self.assertTrue(label.endswith("_Custom2"))
        self.assertEqual(msbt.split_utf8_arg_segments(doc.txt_entries[doc.labels[label]]), ["字面{0} / ",0,"\n改"])
        label=t.fork_item_text_label(WOOD,"名前",initial_text="")
        self.assertEqual(doc.get_texts()[label], "")
        doc._set_blob(label,b"\x0e\x02\x00")
        with self.assertRaises(ValueError):
            t.fork_item_text_label(WOOD,"名前",initial_text="无法解码")
        row.values["名前"]="Missing"
        with self.assertRaises(ValueError):
            t.fork_item_text_label(WOOD,"名前")

    def test_template_fork_and_rollback(self):
        for session,kind,token in ((self.jobs,"job_support","騎兵"), (self.people,"person_growth_list",GLID)):
            key=guard.template_key(kind,token)
            owner=first_owner(self.snap,kind,token)
            before=guard.template_body(session,key)
            original=copy.deepcopy(before)
            trial=guard.working_copy(session)
            if kind=="job_support":
                trial.apply_support_group_delta(token,1,include_lv0=False)
            else:
                trial.set_growth_list_step(token,0,"1","軽騎兵")
            report=guard.build_modify_impact_report(self.snap,owner,template_keys=[key])
            new=guard.isolate_edits(session,trial,report)
            self.assertEqual(guard.template_body(trial,key),original)
            self.assertNotEqual(guard.template_body(trial,guard.template_key(kind,new)),original)
            self.assertEqual(guard._entity(trial,owner)[0].values[key.table],new)
            bf=trial.cur_job if kind=="job_support" else trial.cur_bins["growth"]
            self.assertTrue(any(g.name==new for g in gb.read_bin(gb.write_bin(bf)).table(key.table).groups))
            def fail(t):
                if kind=="job_support":
                    t.clone_support_group(token,new,assign_to_jid=owner)
                else:
                    t.clone_growth_list_group(token,new,assign_to_pid=owner)
                raise ValueError("绑定失败")
            with self.assertRaises(ValueError):
                guard.fork_and_apply(session,fail)
            self.assertEqual(guard._entity(session,owner)[0].values[key.table],token)
            self.assertIsNone(guard.template_body(session,guard.template_key(kind,new)))

    def test_global_save_delete_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"active"/"romfs"
            gd = root/"GameData"
            gd.mkdir(parents=True)
            iss = ic.ItemConfigSession(ROOT, root)
            ps = pc.PersonConfigSession(ROOT, root)
            iid, pid = "IID_GuardExample", "PID_GuardExample"
            bundle = save.GlobalSessionBundle(ROOT, root, item_skill_session=iss, person_session=ps)

            def create():
                iss.clone_item_row(0, iid)
                ps.clone_or_create_person("PID_カイ", pid, name_zh="护栏", short_ident="GuardExample",
                                           clone_growth=False, clone_profile=False, clone_asset=False)
                self.assertNotIn(iid, iss._deleted_item_ids)
                self.assertNotIn(pid, ps._deleted_person_ids)

            def delete():
                iss.delete_added_item_row(len(iss.items_table().rows)-1)
                ps.delete_added_person(pid)
                self.assertIn(iid, iss._deleted_item_ids)
                self.assertIn(pid, ps._deleted_person_ids)

            create()
            delete()
            ps.restore_deleted_person(pid)
            iss.restore_deleted_item(iid)
            self.assertFalse(iss._deleted_item_ids or ps._deleted_person_ids)
            delete()
            create()
            save.save_all_to_mod_dir(bundle)
            delete()
            self.assertFalse(ic.ItemConfigSession(ROOT, root)._deleted_item_ids)
            self.assertFalse(pc.PersonConfigSession(ROOT, root)._deleted_person_ids)
            # Neither editor has opened a map. Check on-disk dependencies in both output modes.
            battle = gb.read_bin(GD/STAGE)
            row = battle.table("配置").groups[0].rows[0]
            old_item, old_person = row.values["アイテム１"], row.values["個人"]
            row.values.update({"アイテム１":iid, "個人":pid})
            path = put(root, STAGE, battle)
            output = Path(tmp)/"export"
            output.mkdir()
            old = [(p,p.read_bytes()) for p in gd.rglob("*.bin")]
            for fn in (lambda:save.save_all_to_mod_dir(bundle), lambda:save.export_unified_romfs(bundle,output)):
                with self.assertRaises(save.GlobalValidationError) as exc:
                    fn()
                self.assertIn(pid,str(exc.exception))
                self.assertIn(iid,str(exc.exception))
                self.assertIn(STAGE,str(exc.exception))
                self.assertTrue(all(p.read_bytes()==data for p,data in old))
                self.assertFalse(list(output.iterdir()))
                self.assertIn(iid,iss._deleted_item_ids)
                self.assertIn(pid,ps._deleted_person_ids)
            path.rename(path.with_name("SC11_07_Display.bin"))
            growth = gb.read_bin(GD/"Growth.bin")
            step = next(r for g in growth.table("成長リスト").groups for r in g.rows if r.values["カテゴリ"]==4)
            step.values["1"] = iid.removeprefix("IID_")
            growth_path = put(root,"Growth.bin",growth)
            with self.assertRaisesRegex(save.GlobalValidationError,"Growth.bin"):
                save.save_all_to_mod_dir(bundle)
            growth_path.unlink()
            exported = save.export_unified_romfs(bundle, output)
            self.assertTrue(any("_Display" in w and "高危" in w for w in exported["warnings"]))
            self.assertIn(iid,iss._deleted_item_ids)
            self.assertIn(pid,ps._deleted_person_ids)
            # A staged map supersedes the still-linked disk map in this save.
            put(root, STAGE, battle)
            ms = mc.MapConfigSession(ROOT,root)
            bundle.map_session = ms
            unit = ms.dispos_groups(ms.stage_by_id("SC11_07"))[0].rows[0]
            unit.values.update({"アイテム１":old_item, "個人":old_person})
            ms.mark_bin_dirty(STAGE)
            result = save.save_all_to_mod_dir(bundle)
            self.assertTrue(any("_Display" in w and "高危" in w for w in result["warnings"]))
            self.assertFalse(iss._deleted_item_ids or ps._deleted_person_ids)
            # Deleted skill non-regression check.
            sid = "SID_GuardSkill"
            iss.clone_skill_row(0, sid)
            iss.delete_added_skill_row(len(iss.skill_table().rows) - 1)
            job_sk = gb.read_bin(GD/"Job.bin")
            jrow = job_sk.table("兵種").rows[0]
            jrow.values["味方スキル"] = list(jrow.values.get("味方スキル") or []) + [sid]
            put(root, "Job.bin", job_sk)
            bundle.map_session = None
            with self.assertRaises(save.GlobalValidationError) as sk_exc:
                save.save_all_to_mod_dir(bundle)
            self.assertIn(sid, str(sk_exc.exception))

    def test_entry_points(self):
        for editor, methods in {
            "person": "apply_edits add_learnset_row remove_learnset_row add_growth_list_step edit_growth_list_step remove_growth_list_step revert_growth_list delete_person",
            "item": "apply_item_edit apply_legion_edit apply_art_edit apply_lottery_edit add_lottery_item remove_lottery_item delete_item",
            "skill": "apply_skill_edit apply_range_edit delete_skill",
            "job": "apply_current_form apply_job_support_binding apply_support_group_edits quick_support_delta copy_support_from_other undo_current_support_group restore_current_support_group_vanilla delete_current_support_group apply_ride_edits quick_ride_all_tiers_delta add_ride_skill remove_ride_skill undo_current_ride restore_current_ride_vanilla",
            "map":"apply_person_edit run_batch",
        }.items():
            funcs: dict[str, ast.FunctionDef] = {}
            for ui_path in [ROOT / f"{editor}_config_ui.py", *sorted(ROOT.glob(f"{editor}_config_ui_*.py"))]:
                module = ast.parse(ui_path.read_text(encoding="utf-8"), filename=ui_path.name)
                for n in ast.walk(module):
                    if isinstance(n, ast.FunctionDef):
                        funcs[n.name] = n
            for name in methods.split():
                calls = {n.func.attr for n in ast.walk(funcs["_"+name])
                         if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)}
                self.assertTrue(calls & {"guarded_edit","guarded_delete","guard_map_person","guard_map_batch"},name)

    def test_host_decisions_without_display(self):
        import mod_ref_ui as ui
        s = guard.working_copy(self.items)
        host = SimpleNamespace(_mute_normal_impact_preview=False, notify_editor_data_changed=lambda:None,
                               ensure_fresh_guard_snapshot=lambda **kw:self.snap,
                               set_impact_mute=lambda v:setattr(host,"_mute_normal_impact_preview",v))
        editor = SimpleNamespace(impact_guard_host=host,session=s)
        index = s.find_item_row(WOOD).idx
        original = s.msg_text("MIID_WoodSword")
        with patch.object(ui,"ImpactPreviewDialog") as dlg, patch.object(ui.messagebox,"showerror",side_effect=AssertionError):
            dlg.return_value.show.return_value = ui.GuardDecision("apply",mute=True)
            for i in (17,18):
                ui.guarded_edit(editor,WOOD,lambda t:t.update_item_row(index,{"値段":i}))
            self.assertTrue(host._mute_normal_impact_preview)
            self.assertEqual(dlg.call_count,1)
            dlg.return_value.show.return_value = ui.GuardDecision("fork_and_apply")
            ui.guarded_edit(editor,WOOD,lambda t:t.update_item_row(index,{},name_zh="独立名称"))
            self.assertEqual(dlg.call_count,2)
            self.assertFalse(dlg.call_args.args[1].can_mute)
            self.assertEqual(s.item_name(WOOD),"独立名称")
            self.assertEqual(s.msg_text("MIID_WoodSword"),original)
            self.assertEqual(s.find_item_row(WOOD).values["ヘルプ"],"MIID_H_WoodSword1")
            dlg.return_value.show.return_value = ui.GuardDecision("jump",self.snap.get_entity(WOOD).jump_target)
            seen = []
            host.open_reference_target = seen.append
            self.assertIsNone(ui.guarded_edit(editor,WOOD,lambda t:t.update_item_row(index,{},help_zh="不应应用")))
            self.assertEqual(seen,[self.snap.get_entity(WOOD).jump_target])
            self.assertNotEqual(s.msg_text("MIID_H_WoodSword1"),"不应应用")

    def test_map_batch_cancel(self):
        import mod_ref_ui as ui
        session = mc.MapConfigSession(ROOT)
        host = SimpleNamespace(_mute_normal_impact_preview=False,
                               ensure_fresh_guard_snapshot=lambda **kw:self.snap)
        editor = SimpleNamespace(impact_guard_host=host,session=session)
        with patch.object(ui,"ImpactPreviewDialog") as dlg, patch.object(ui.messagebox,"showerror",side_effect=AssertionError):
            dlg.return_value.show.return_value = ui.GuardDecision("cancel")
            self.assertFalse(ui.guard_map_batch(editor, ["SC00_01"], 1, 1.0))
            dlg.assert_called_once()
            self.assertFalse(session._dirty_bins)
            self.assertFalse(session._cur_bins)

    def test_real_tk(self):
        # On macOS Cocoa can abort the process before tkinter raises TclError.
        probe = subprocess.run([sys.executable, "-c", "import tkinter as t; t.Tk().destroy()"],
                               capture_output=True, timeout=15)
        if probe.returncode:
            self.skipTest(f"Tk display unavailable (probe exit {probe.returncode})")
        import tkinter as tk
        from tkinter import ttk
        import mod_ref_ui as ui
        import mod_viewer as mv
        from contextlib import ExitStack

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            for name in ("showinfo", "showerror", "showwarning", "askyesno", "askyesnocancel", "askokcancel"):
                stack.enter_context(patch.object(ui.messagebox,name,side_effect=AssertionError("unexpected "+name)))
            stack.enter_context(patch.object(ui._GuardDialog, "show", side_effect=AssertionError("unexpected guard")))
            mod = Path(tmp)/"romfs"
            (mod/"GameData").mkdir(parents=True)
            app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=mod, initial_mode="item_edit")
            stack.callback(app.destroy)
            app.update_idletasks()
            for name in ("item","skill","person","job","map"):
                app._select_mode(name+"_edit")
                ed = getattr(app,"_"+name+"_editor")
                self.assertIsInstance(ed.shared_banner,ui.SharedTemplateBanner)
                self.assertIs(ed.impact_guard_host,app)
            app._theme_key.set("dark")
            app._apply_appearance()
            app._select_mode("item_edit")
            ed = app._item_editor
            self.assertTrue(ed.select_item_by_id(WOOD))
            snap=app.ensure_fresh_guard_snapshot()
            ed.shared_banner.refresh(snap,WOOD)
            self.assertEqual(len(ed.shared_banner.alerts),3)
            key=guard.template_key("person_learnset",LEARN)
            report=guard.build_modify_impact_report(snap,"",template_keys=[key])
            dlg=ui.ImpactPreviewDialog(ed,report)
            self.assertEqual(dlg.offset,100)
            dlg.more.invoke()
            self.assertEqual(dlg.offset,200)
            self.assertFalse(any(isinstance(w,ttk.Checkbutton) for w in dlg.bar.winfo_children()))
            self.assertTrue(hasattr(dlg, "fork_button"))
            self.assertTrue(dlg.fork_button.instate(["disabled"]))
            dlg.tree.focus("0")
            dlg.jump(SimpleNamespace(keysym="Return"))
            self.assertEqual(dlg.result,ui.GuardDecision("jump",report.impacted_hits[0].jump_target))
            # Verify growth list fork syncs person snapshot without creating a false draft.
            app._select_mode("person_edit")
            ped = app._person_editor
            glid_owner = first_owner(snap, "person_growth_list", GLID)
            self.assertTrue(ped.select_person_by_id(glid_owner))
            self.assertFalse(ped.has_unapplied_draft())
            gl_key = guard.template_key("person_growth_list", GLID)
            with patch.object(ui.ImpactPreviewDialog, "show", lambda d: (d.fork_button.invoke(), d.result)[1]):
                res = ui.guarded_edit(ped, glid_owner, lambda t: t.set_growth_list_step(GLID, 0, "1", "軽騎兵"), template=gl_key)
            self.assertIsNotNone(res)
            self.assertTrue(res.binding and res.binding != GLID)
            self.assertFalse(ped.has_unapplied_draft())
            app._select_mode("item_edit")
            ed = app._item_editor
            self.assertTrue(ed.select_item_by_id(WOOD))
            ed.shared_banner.refresh(app.ensure_fresh_guard_snapshot(), WOOD)
            for managed in (True,False):
                hit=report.impacted_hits[0]
                dr=guard.DeleteReport("IID_X",(hit,) if managed else (),() if managed else (hit,))
                dlg=ui.DeleteDependencyDialog(ed,dr)
                self.assertTrue(dlg.delete.instate(["disabled"]))
                if not managed:
                    next(w for w in dlg.bar.winfo_children() if isinstance(w,ttk.Checkbutton)).invoke()
                    dlg.delete.invoke()
                    self.assertEqual(dlg.result.action,"delete")
                else:
                    dlg.destroy()
            ed._name_zh_var.set("独立的剑")
            def choose_fork(dlg):
                dlg.fork_button.invoke()
                return dlg.result
            with patch.object(ui.ImpactPreviewDialog,"show",choose_fork):
                self.assertTrue(ed._apply_item_edit())
            self.assertEqual(ed.session.item_name(WOOD),"独立的剑")
            self.assertNotEqual(ed.session.msg_text("MIID_WoodSword"),"独立的剑")
            ed._var("値段").set("871")
            before=ed.session.find_item_row(WOOD).values["値段"]
            def jump(dlg):
                dlg.deiconify()
                dlg.update_idletasks()
                dlg.tree.see("0")
                dlg.update_idletasks()
                y=dlg.tree.bbox("0")[1]+2
                dlg.jump(SimpleNamespace(keysym="??",y=y))
                return dlg.result
            with patch.object(app,"open_reference_target") as router, patch.object(
                    ui.ImpactPreviewDialog,"show",jump):
                self.assertFalse(ed._apply_item_edit())
                router.assert_called_once()
            self.assertEqual(before,ed.session.find_item_row(WOOD).values["値段"])
            self.assertEqual(ed._var("値段").get(),"871")
            def open_global(dlg):
                dlg.global_btn.invoke()
                return dlg.result
            with patch.object(app,"open_global_ref_query") as route, patch.object(
                    ui.ImpactPreviewDialog,"show",open_global):
                self.assertFalse(ed._apply_item_edit())
                route.assert_called_once_with(WOOD)
            def mute(dlg):
                dlg.mute.set(True)
                dlg.confirm.invoke()
                return dlg.result
            with patch.object(ui.ImpactPreviewDialog,"show",mute):
                self.assertTrue(ed._apply_item_edit())
            self.assertTrue(app._mute_normal_impact_preview)
            app.restore_impact_btn.invoke()
            self.assertFalse(app._mute_normal_impact_preview)
            # SharedTemplateBanner direct fork action on shared help label (no unapplied draft).
            ed.shared_banner.refresh(app.ensure_fresh_guard_snapshot(), WOOD)
            help_fork_btn = next(w for w in ed.shared_banner.actions.winfo_children()
                                 if isinstance(w, ttk.Button) and w.cget("text") == "独立说明")
            help_fork_btn.invoke()
            self.assertNotEqual(ed.session.find_item_row(WOOD).values["ヘルプ"], "MIID_H_WoodSword1")
            for method, path in ((app.set_mod_dir,mod),(app.set_vanilla_dir,ROOT)):
                app.set_impact_mute(True)
                with patch.object(app,"_confirm_discard_unsaved",return_value=True):
                    self.assertTrue(method(path))
                self.assertFalse(app._mute_normal_impact_preview)

    def test_p1_01_same_size_same_mtime_disk_overwrite_invalidates_all_caches(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "active" / "romfs"
            gd = root / "GameData"
            gd.mkdir(parents=True)
            battle_a = gb.read_bin(GD / STAGE)
            row_a = battle_a.table("配置").groups[0].rows[0]
            row_a.values["アイテム１"] = "IID_TestA"
            bytes_a = gb.write_bin(battle_a)
            battle_b = gb.read_bin(GD / STAGE)
            row_b = battle_b.table("配置").groups[0].rows[0]
            row_b.values["アイテム１"] = "IID_TestB"
            bytes_b = gb.write_bin(battle_b)
            self.assertEqual(len(bytes_a), len(bytes_b))

            stage_path = gd / STAGE
            stage_path.parent.mkdir(parents=True, exist_ok=True)
            stage_path.write_bytes(bytes_a)
            st_a = stage_path.stat()

            # Warm GlobalRefIndexManager snapshot and _DISK_FRAG_CACHE (via deleted_dependencies).
            mgr = idx.GlobalRefIndexManager(ROOT, root)
            snap_a = guard.ensure_fresh_guard_snapshot(mgr)
            self.assertTrue(guard.check_delete_dependencies(snap_a, "IID_TestA").managed_blockers)
            self.assertFalse(guard.check_delete_dependencies(snap_a, "IID_TestB").managed_blockers)

            iss = ic.ItemConfigSession(ROOT, root)
            bundle = save.GlobalSessionBundle(ROOT, root, item_skill_session=iss)
            view_a = save._LayeredDataView(bundle, {}, mode="save", mod_data_root=root)
            blockers_a, _ = guard.deleted_dependencies(view_a, {}, {"IID_TestA"})
            self.assertTrue(any("IID_TestA" in b and STAGE in b for b in blockers_a))

            # Overwrite in place with equal-length IID_TestB and restore exact atime/mtime.
            stage_path.write_bytes(bytes_b)
            os.utime(stage_path, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))
            st_b = stage_path.stat()
            self.assertEqual(st_a.st_size, st_b.st_size)
            self.assertEqual(st_a.st_mtime_ns, st_b.st_mtime_ns)

            # Pre-commit check against old snapshot MUST reject stale version.
            with self.assertRaises(ValueError):
                guard.ensure_fresh_guard_snapshot(mgr, expected=snap_a)

            # Fresh snapshot must reparse exactly 1 file and detect IID_TestB for preview & delete.
            before_parses = mgr.file_parse_count
            snap_b = guard.ensure_fresh_guard_snapshot(mgr)
            self.assertEqual(mgr.file_parse_count - before_parses, 1)
            self.assertTrue(guard.check_delete_dependencies(snap_b, "IID_TestB").managed_blockers)
            self.assertTrue(guard.build_modify_impact_report(snap_b, "IID_TestB", ["値段"]).impacted_hits)
            # Subsequent unchanged check must not reparse any .bin file.
            self.assertIs(guard.ensure_fresh_guard_snapshot(mgr), snap_b)
            self.assertEqual(mgr.file_parse_count - before_parses, 1)

            # deleted_dependencies, save_all_to_mod_dir, and export_unified_romfs must detect IID_TestB
            # without manually clearing _DISK_FRAG_CACHE.
            view_b = save._LayeredDataView(bundle, {}, mode="save", mod_data_root=root)
            blockers_b, _ = guard.deleted_dependencies(view_b, {}, {"IID_TestB"})
            self.assertTrue(any("IID_TestB" in b and STAGE in b for b in blockers_b))

            iss.clone_item_row(0, "IID_TestB")
            save.save_all_to_mod_dir(bundle)
            iss.delete_added_item_row(len(iss.items_table().rows) - 1)
            out_dir = Path(tmp) / "export"
            out_dir.mkdir()
            for fn in (lambda: save.save_all_to_mod_dir(bundle), lambda: save.export_unified_romfs(bundle, out_dir)):
                with self.assertRaises(save.GlobalValidationError) as exc:
                    fn()
                self.assertIn("IID_TestB", str(exc.exception))
                self.assertIn(STAGE, str(exc.exception))

    def test_p1_02_clone_item_and_skill_never_overwrite_shared_msbt_and_atomic_rollback(self):
        # 1. Item clone colliding with MIID_WoodSword (11 users) and MIID_H_WoodSword1 (7 users)
        t_item = guard.working_copy(self.items)
        wood_doc = t_item.item_msg_doc
        orig_wood_name = wood_doc.txt_entries[wood_doc.labels["MIID_WoodSword"]]
        orig_wood_help = wood_doc.txt_entries[wood_doc.labels["MIID_H_WoodSword1"]]
        wood_idx = t_item.find_item_row(WOOD).idx
        new_item_idx = t_item.clone_item_row(
            wood_idx,
            "IID_WoodSword",
            new_name_label="MIID_WoodSword",
            new_name_zh="test_name",
            new_help_label="MIID_H_WoodSword1",
            new_help_zh="test_help",
        )
        new_item_row = t_item.items_table().rows[new_item_idx]
        self.assertEqual(new_item_row.values["名前"], "MIID_WoodSword_Custom1")
        self.assertEqual(new_item_row.values["ヘルプ"], "MIID_H_WoodSword1_Custom1")
        self.assertEqual(wood_doc.txt_entries[wood_doc.labels["MIID_WoodSword"]], orig_wood_name)
        self.assertEqual(wood_doc.txt_entries[wood_doc.labels["MIID_H_WoodSword1"]], orig_wood_help)
        self.assertEqual(t_item.msg_text("MIID_WoodSword_Custom1"), "test_name")
        self.assertEqual(t_item.msg_text("MIID_H_WoodSword1_Custom1"), "test_help")

        # 2. Item clone fault injection on 2nd MSBT key rolls back cleanly
        raw_item_before = wood_doc.to_bytes()
        item_cnt_before = len(t_item.items_table().rows)
        dirty_item_before = (t_item._item_dirty, t_item._msg_dirty)
        real_item_upd = t_item._update_doc_msg_text
        item_calls = {"n": 0}
        def fail_second_item(doc, van_arg_labels, label, text):
            item_calls["n"] += 1
            if item_calls["n"] == 2:
                raise RuntimeError("injected item help failure")
            return real_item_upd(doc, van_arg_labels, label, text)
        with patch.object(t_item, "_update_doc_msg_text", side_effect=fail_second_item):
            with self.assertRaisesRegex(RuntimeError, "injected item help failure"):
                t_item.clone_item_row(
                    wood_idx,
                    "IID_WoodSword_Fail",
                    new_name_label="MIID_WoodSword",
                    new_name_zh="fail_name",
                    new_help_label="MIID_H_WoodSword1",
                    new_help_zh="fail_help",
                )
        self.assertEqual(wood_doc.to_bytes(), raw_item_before)
        self.assertEqual(len(t_item.items_table().rows), item_cnt_before)
        self.assertEqual((t_item._item_dirty, t_item._msg_dirty), dirty_item_before)
        self.assertNotIn("MIID_WoodSword_Custom2", wood_doc.labels)

        # 3. Skill clone colliding with MSID_FrozenSong (19 users) and shared MSID_H_*
        t_sk = guard.working_copy(self.items)
        sk_doc = t_sk.skill_msg_doc
        orig_frozen_name = sk_doc.txt_entries[sk_doc.labels["MSID_FrozenSong"]]
        frozen_row = next(r for r in t_sk.skill_table().rows if r.values.get("名前") == "MSID_FrozenSong")
        shared_help_lbl = str(frozen_row.values.get("ヘルプ", ""))
        self.assertTrue(shared_help_lbl and shared_help_lbl in sk_doc.labels)
        orig_frozen_help = sk_doc.txt_entries[sk_doc.labels[shared_help_lbl]]
        new_sk_idx = t_sk.clone_skill_row(
            frozen_row.idx,
            "SID_FrozenSong",
            new_name_label="MSID_FrozenSong",
            new_name_zh="test_name",
            new_help_label=shared_help_lbl,
            new_help_zh="test_help",
        )
        new_sk_row = t_sk.skill_table().rows[new_sk_idx]
        self.assertEqual(new_sk_row.values["名前"], "MSID_FrozenSong_Custom1")
        self.assertEqual(new_sk_row.values["ヘルプ"], f"{shared_help_lbl}_Custom1")
        self.assertEqual(sk_doc.txt_entries[sk_doc.labels["MSID_FrozenSong"]], orig_frozen_name)
        self.assertEqual(sk_doc.txt_entries[sk_doc.labels[shared_help_lbl]], orig_frozen_help)
        self.assertEqual(t_sk.skill_msg_text("MSID_FrozenSong_Custom1"), "test_name")
        self.assertEqual(t_sk.skill_msg_text(f"{shared_help_lbl}_Custom1"), "test_help")

        # 4. Skill clone fault injection on 2nd MSBT key rolls back cleanly
        raw_sk_before = sk_doc.to_bytes()
        sk_cnt_before = len(t_sk.skill_table().rows)
        sk_rows_len_before = len(t_sk._skill_rows)
        all_sk_len_before = len(t_sk.all_skills)
        dirty_sk_before = (t_sk._skill_dirty, t_sk._skill_msg_dirty)
        real_sk_upd = t_sk._update_doc_msg_text
        sk_calls = {"n": 0}
        def fail_second_sk(doc, van_arg_labels, label, text):
            sk_calls["n"] += 1
            if sk_calls["n"] == 2:
                raise RuntimeError("injected skill help failure")
            return real_sk_upd(doc, van_arg_labels, label, text)
        with patch.object(t_sk, "_update_doc_msg_text", side_effect=fail_second_sk):
            with self.assertRaisesRegex(RuntimeError, "injected skill help failure"):
                t_sk.clone_skill_row(
                    frozen_row.idx,
                    "SID_FrozenSong_Fail",
                    new_name_label="MSID_FrozenSong",
                    new_name_zh="fail_name",
                    new_help_label=shared_help_lbl,
                    new_help_zh="fail_help",
                )
        self.assertEqual(sk_doc.to_bytes(), raw_sk_before)
        self.assertEqual(len(t_sk.skill_table().rows), sk_cnt_before)
        self.assertEqual(len(t_sk._skill_rows), sk_rows_len_before)
        self.assertEqual(len(t_sk.all_skills), all_sk_len_before)
        self.assertEqual((t_sk._skill_dirty, t_sk._skill_msg_dirty), dirty_sk_before)
        self.assertNotIn("MSID_FrozenSong_Custom2", sk_doc.labels)

    def test_p2_01_item_fork_preserves_dlc_skills_and_filters_special_rows(self):
        sess = ic.ItemConfigSession(ROOT, None)
        dlc_sid = "SID_[e]天帝の剣[効果]"
        before_keys = set(sess._skill_rows.keys())
        before_count = len(sess._skill_rows)
        before_desc = sess.describe_skill(dlc_sid)
        before_all_skills = list(sess.all_skills)
        before_origins = dict(sess._skill_origin_cache)
        self.assertIsNotNone(before_desc)
        self.assertFalse(any(k.startswith("SID_>") for k in before_keys))

        new_label = guard.fork_and_apply(
            sess,
            lambda trial: trial.fork_item_text_label(WOOD, "名前", initial_text="木剑独立测试"),
        )
        self.assertNotEqual(new_label, "MIID_WoodSword")
        self.assertEqual(len(sess._skill_rows), before_count)
        self.assertEqual(set(sess._skill_rows.keys()), before_keys)
        self.assertFalse(any(k.startswith("SID_>") for k in sess._skill_rows))
        self.assertEqual(sess.describe_skill(dlc_sid), before_desc)
        self.assertEqual(sess.all_skills, before_all_skills)
        self.assertEqual(sess._skill_origin_cache, before_origins)

    def test_r2_p1_01_clone_empty_text_existing_label_and_missing_msbt_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "active" / "romfs"
            (root / "GameData").mkdir(parents=True)
            iss = ic.ItemConfigSession(ROOT, root)
            bundle = save.GlobalSessionBundle(ROOT, root, item_skill_session=iss)

            # 1. Skill clone when source help text is an explicit empty string ""
            src_sk = next(r for r in iss.skill_table().rows if r.values.get("ヘルプ") and r.values["ヘルプ"] in iss.skill_msg_doc.labels)
            src_help_lbl = str(src_sk.values["ヘルプ"])
            iss.set_skill_msg_text(src_help_lbl, "")
            self.assertEqual(iss.skill_msg_text(src_help_lbl), "")
            new_sid = "SID_TEST_EmptyCopy"
            new_idx = iss.clone_skill_row(
                src_sk.idx,
                new_sid,
                new_name_label="MSID_TEST_EmptyCopy",
                new_name_zh="",
                new_help_label="MSID_H_TEST_EmptyCopy",
                new_help_zh=iss.skill_msg_text(src_help_lbl),
            )
            cloned_sk = iss.skill_table().rows[new_idx]
            self.assertEqual(cloned_sk.values["名前"], "MSID_TEST_EmptyCopy")
            self.assertEqual(cloned_sk.values["ヘルプ"], "MSID_H_TEST_EmptyCopy")
            self.assertIn("MSID_TEST_EmptyCopy", iss.skill_msg_doc.labels)
            self.assertIn("MSID_H_TEST_EmptyCopy", iss.skill_msg_doc.labels)

            # 2. Item clone with explicit empty name string ""
            wood_idx = iss.find_item_row(WOOD).idx
            new_item_idx = iss.clone_item_row(
                wood_idx,
                "IID_TEST_EmptyItem",
                new_name_label="MIID_TEST_EmptyItem",
                new_name_zh="",
                new_help_label="MIID_H_TEST_EmptyItem",
                new_help_zh="",
            )
            cloned_it = iss.items_table().rows[new_item_idx]
            self.assertIn(cloned_it.values["名前"], iss.item_msg_doc.labels)
            self.assertIn(cloned_it.values["ヘルプ"], iss.item_msg_doc.labels)

            # 3. Save and reload: verify NO dangling MSBT keys exist on disk
            save.save_all_to_mod_dir(bundle)
            reloaded = ic.ItemConfigSession(ROOT, root)
            self.assertIn("MSID_TEST_EmptyCopy", reloaded.skill_msg_doc.labels)
            self.assertIn("MSID_H_TEST_EmptyCopy", reloaded.skill_msg_doc.labels)
            self.assertEqual(reloaded.skill_msg_text("MSID_TEST_EmptyCopy"), "")
            self.assertEqual(reloaded.skill_msg_text("MSID_H_TEST_EmptyCopy"), "")
            self.assertIn("MIID_TEST_EmptyItem", reloaded.item_msg_doc.labels)
            self.assertIn("MIID_H_TEST_EmptyItem", reloaded.item_msg_doc.labels)
            self.assertEqual(reloaded.msg_text("MIID_TEST_EmptyItem"), "")
            self.assertEqual(reloaded.msg_text("MIID_H_TEST_EmptyItem"), "")

            # 4. Passing existing occupied label with text=None binds directly without dangling _Custom1
            wood_raw_before = reloaded.item_msg_doc.txt_entries[reloaded.item_msg_doc.labels["MIID_WoodSword"]]
            bind_idx = reloaded.clone_item_row(
                reloaded.find_item_row(WOOD).idx,
                "IID_TEST_BindExisting",
                new_name_label="MIID_WoodSword",
                new_name_zh=None,
            )
            self.assertEqual(reloaded.items_table().rows[bind_idx].values["名前"], "MIID_WoodSword")
            self.assertNotIn("MIID_WoodSword_Custom1", reloaded.item_msg_doc.labels)
            self.assertEqual(
                reloaded.item_msg_doc.txt_entries[reloaded.item_msg_doc.labels["MIID_WoodSword"]],
                wood_raw_before,
            )

            # 5. Missing MSBT doc must reject cloning when a label is requested
            no_item_doc = guard.working_copy(reloaded)
            no_item_doc.item_msg_doc = None
            with self.assertRaisesRegex(ValueError, "Item.msbt.zst"):
                no_item_doc.clone_item_row(
                    no_item_doc.find_item_row(WOOD).idx,
                    "IID_TEST_NoDoc",
                    new_name_label="MIID_TEST_NoDoc",
                    new_name_zh="无文本包",
                )
            no_sk_doc = guard.working_copy(reloaded)
            no_sk_doc.skill_msg_doc = None
            with self.assertRaisesRegex(ValueError, "Skill.msbt.zst"):
                no_sk_doc.clone_skill_row(
                    0,
                    "SID_TEST_NoDoc",
                    new_name_label="MSID_TEST_NoDoc",
                    new_name_zh="无文本包",
                )

    def test_r2_p2_01_clone_skill_describe_failure_full_rollback(self):
        t_sk = guard.working_copy(self.items)
        t_sk._deleted_skill_ids.add("SID_TEST_DescribeFail")
        sk_doc_before = t_sk.skill_msg_doc.to_bytes()
        msgs_before = dict(t_sk._skill_msgs)
        rows_len_before = len(t_sk.skill_table().rows)
        skill_rows_before = dict(t_sk._skill_rows)
        all_skills_before = list(t_sk.all_skills)
        deleted_before = set(t_sk._deleted_skill_ids)
        dirty_before = (t_sk._skill_dirty, t_sk._skill_msg_dirty)
        rev_before = t_sk._session_rev
        with patch.object(t_sk, "describe_skill", side_effect=RuntimeError("injected describe_skill failure")):
            with self.assertRaisesRegex(RuntimeError, "injected describe_skill failure"):
                t_sk.clone_skill_row(
                    0,
                    "SID_TEST_DescribeFail",
                    new_name_label="MSID_TEST_DescribeFail",
                    new_name_zh="失败特技",
                    new_help_label="MSID_H_TEST_DescribeFail",
                    new_help_zh="失败说明",
                )
        self.assertEqual(t_sk.skill_msg_doc.to_bytes(), sk_doc_before)
        self.assertEqual(t_sk._skill_msgs, msgs_before)
        self.assertEqual(len(t_sk.skill_table().rows), rows_len_before)
        self.assertEqual(t_sk._skill_rows, skill_rows_before)
        self.assertEqual(t_sk.all_skills, all_skills_before)
        self.assertEqual(t_sk._deleted_skill_ids, deleted_before)
        self.assertEqual((t_sk._skill_dirty, t_sk._skill_msg_dirty), dirty_before)
        self.assertEqual(t_sk._session_rev, rev_before)
        self.assertNotIn("MSID_TEST_DescribeFail", t_sk.skill_msg_doc.labels)
        self.assertNotIn("MSID_H_TEST_DescribeFail", t_sk.skill_msg_doc.labels)

    def test_r2_p2_02_skill_fork_and_shared_edit_sync_all_skills_cache(self):
        import mod_ref_ui as ui
        dlc_sid = "SID_[e]天帝の剣[効果]"
        # 1. Direct Fork API path
        s1 = guard.working_copy(self.items)
        users = s1.find_shared_skill_text_users("MSID_FrozenSong", "名前")
        self.assertGreaterEqual(len(users), 2)
        sid, other_sid = users[0], users[1]
        orig_name = s1.skill_name(sid)
        self.assertEqual(dict((k, n) for k, n, _ in s1.all_skills)[sid], orig_name)
        new_lbl = guard.fork_and_apply(
            s1,
            lambda trial: trial.fork_skill_text_label(sid, "名前", initial_text="新名称"),
        )
        self.assertNotEqual(new_lbl, "MSID_FrozenSong")
        all_map = {k: n for k, n, _ in s1.all_skills}
        self.assertEqual(s1.skill_name(sid), "新名称")
        self.assertEqual(all_map[sid], "新名称")
        self.assertEqual(all_map[other_sid], orig_name)
        self.assertIsNotNone(s1.describe_skill(dlc_sid))

        # 2. UI guarded_edit Fork-and-Apply path
        s2 = guard.working_copy(self.items)
        host = SimpleNamespace(
            _mute_normal_impact_preview=False,
            notify_editor_data_changed=lambda: None,
            ensure_fresh_guard_snapshot=lambda **kw: self.snap,
            set_impact_mute=lambda v: None,
        )
        editor = SimpleNamespace(impact_guard_host=host, session=s2)
        with patch.object(ui, "ImpactPreviewDialog") as dlg:
            dlg.return_value.show.return_value = ui.GuardDecision("fork_and_apply")
            out = ui.guarded_edit(
                editor,
                sid,
                lambda trial: trial.update_skill_row(sid, {}, name_zh="独立特技名"),
            )
        self.assertIsNotNone(out)
        all_map2 = {k: n for k, n, _ in s2.all_skills}
        self.assertEqual(s2.skill_name(sid), "独立特技名")
        self.assertEqual(all_map2[sid], "独立特技名")
        self.assertEqual(all_map2[other_sid], orig_name)
        self.assertIsNotNone(s2.describe_skill(dlc_sid))

        # 3. Ordinary shared text edit updates ALL sharing skills in all_skills
        s2.set_skill_msg_text("MSID_FrozenSong", "共享新名")
        all_map3 = {k: n for k, n, _ in s2.all_skills}
        self.assertEqual(all_map3[other_sid], "共享新名")
        self.assertEqual(all_map3[sid], "独立特技名")

    def test_r3_p2_01_live_apply_failure_rolls_back_session_completely(self):
        import mod_ref_ui as ui
        # 1. Direct set_skill_msg_text failure rolls back MSBT, _skill_msgs, all_skills, dirty, rev
        s1 = guard.working_copy(self.items)
        doc_before = s1.skill_msg_doc.to_bytes()
        msgs_before = dict(s1._skill_msgs)
        all_before = list(s1.all_skills)
        dirty_before = (s1._skill_dirty, s1._skill_msg_dirty)
        rev_before = s1._session_rev
        with patch.object(s1, "describe_skill", side_effect=RuntimeError("set_skill_msg boom")):
            with self.assertRaisesRegex(RuntimeError, "set_skill_msg boom"):
                s1.set_skill_msg_text("MSID_FrozenSong", "不应写入")
        self.assertEqual(s1.skill_msg_doc.to_bytes(), doc_before)
        self.assertEqual(s1._skill_msgs, msgs_before)
        self.assertEqual(s1.all_skills, all_before)
        self.assertEqual((s1._skill_dirty, s1._skill_msg_dirty), dirty_before)
        self.assertEqual(s1._session_rev, rev_before)

        # 2. guarded_edit normal Apply path: trial succeeds, live replay fails -> full rollback
        s2 = guard.working_copy(self.items)
        sid = s2.find_shared_skill_text_users("MSID_FrozenSong", "名前")[0]
        doc2_before = s2.skill_msg_doc.to_bytes()
        msgs2_before = dict(s2._skill_msgs)
        all2_before = list(s2.all_skills)
        dirty2_before = (s2._skill_dirty, s2._skill_msg_dirty)
        rev2_before = s2._session_rev
        host = SimpleNamespace(
            _mute_normal_impact_preview=False,
            notify_editor_data_changed=lambda: None,
            ensure_fresh_guard_snapshot=lambda **kw: self.snap,
            set_impact_mute=lambda v: None,
        )
        editor = SimpleNamespace(impact_guard_host=host, session=s2)
        orig_desc = s2.describe_skill
        def approve_then_break_live():
            # Inject error on the live session ONLY after trial validation passed.
            s2.describe_skill = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("live describe_skill boom"))
            return ui.GuardDecision("apply")
        try:
            with patch.object(ui, "ImpactPreviewDialog") as dlg, \
                 patch.object(ui.messagebox, "showerror") as m_err:
                dlg.return_value.show.side_effect = approve_then_break_live
                res = ui.guarded_edit(
                    editor,
                    sid,
                    lambda t: t.update_skill_row(sid, {}, name_zh="已写入但不应残留"),
                )
            self.assertIsNone(res)
            m_err.assert_called_once()
        finally:
            s2.describe_skill = orig_desc
        self.assertEqual(s2.skill_msg_doc.to_bytes(), doc2_before)
        self.assertEqual(s2._skill_msgs, msgs2_before)
        self.assertEqual(s2.all_skills, all2_before)
        self.assertEqual((s2._skill_dirty, s2._skill_msg_dirty), dirty2_before)
        self.assertEqual(s2._session_rev, rev2_before)

    def test_r3_p2_02_indirect_skill_dependents_cache_synced(self):
        target_sid = "SID_天秤の天冠[効果]"
        caller_sid = "SID_正義の執行"
        # 1. Fork target skill name -> indirect caller summary in all_skills updates
        s1 = guard.working_copy(self.items)
        self.assertEqual(
            dict((k, sm) for k, _, sm in s1.all_skills)[caller_sid],
            s1.describe_skill(caller_sid)["summary"],
        )
        guard.fork_and_apply(
            s1,
            lambda trial: trial.fork_skill_text_label(target_sid, "名前", initial_text="新名称"),
        )
        live_summary = s1.describe_skill(caller_sid)["summary"]
        cached_summary = {k: sm for k, _, sm in s1.all_skills}[caller_sid]
        self.assertIn("新名称", live_summary)
        self.assertEqual(cached_summary, live_summary)

        # 2. Ordinary shared rename via set_skill_msg_text -> indirect caller summary updates
        s2 = guard.working_copy(self.items)
        s2.set_skill_msg_text("MSID_LibraCrown", "共享冠名")
        live_summary2 = s2.describe_skill(caller_sid)["summary"]
        cached_summary2 = {k: sm for k, _, sm in s2.all_skills}[caller_sid]
        self.assertIn("共享冠名", live_summary2)
        self.assertEqual(cached_summary2, live_summary2)

        # 3. Revert row changing 必要スキル -> indirect caller summary matches describe_skill
        caller_idx = next(i for i, r in enumerate(s2.skill_table().rows) if r.key == caller_sid)
        s2.revert_skill_row(caller_idx, to_vanilla=True)
        self.assertEqual(
            {k: sm for k, _, sm in s2.all_skills}[caller_sid],
            s2.describe_skill(caller_sid)["summary"],
        )

    def test_r3_p2_03_clone_skill_rejects_dlc_sid_conflict(self):
        sess = guard.working_copy(self.items)
        dlc_sid = "SID_[e]天帝の剣[効果]"
        doc_before = sess.skill_msg_doc.to_bytes()
        rows_len_before = len(sess.skill_table().rows)
        skill_rows_before = dict(sess._skill_rows)
        all_skills_before = list(sess.all_skills)
        desc_before = sess.describe_skill(dlc_sid)
        dirty_before = (sess._skill_dirty, sess._skill_msg_dirty)
        rev_before = sess._session_rev
        self.assertEqual(sum(1 for k, _, _ in all_skills_before if k == dlc_sid), 1)
        with self.assertRaises(ValueError) as exc:
            sess.clone_skill_row(
                0,
                dlc_sid,
                new_name_label="MSID_DLC_Conflict",
                new_name_zh="冲突",
            )
        self.assertIn("Skill_P1.bin", str(exc.exception))
        self.assertIn(dlc_sid, str(exc.exception))
        self.assertEqual(sess.skill_msg_doc.to_bytes(), doc_before)
        self.assertEqual(len(sess.skill_table().rows), rows_len_before)
        self.assertEqual(sess._skill_rows, skill_rows_before)
        self.assertEqual(sess.all_skills, all_skills_before)
        self.assertEqual(sum(1 for k, _, _ in sess.all_skills if k == dlc_sid), 1)
        self.assertEqual(sess.describe_skill(dlc_sid), desc_before)
        self.assertEqual((sess._skill_dirty, sess._skill_msg_dirty), dirty_before)
        self.assertEqual(sess._session_rev, rev_before)

    def test_r4_p2_01_set_skill_msg_text_aux_failure_rolls_back(self):
        sess = guard.working_copy(self.items)
        new_label = "MSID_TEST_AuxFail"
        self.assertNotIn(new_label, sess.skill_msg_doc.labels)
        doc_before = sess.skill_msg_doc.to_bytes()
        labels_before = dict(sess.skill_msg_doc.labels)
        txt_len_before = len(sess.skill_msg_doc.txt_entries)
        msgs_before = dict(sess._skill_msgs)
        all_before = list(sess.all_skills)
        dirty_before = (sess._skill_dirty, sess._skill_msg_dirty)
        rev_before = sess._session_rev
        with patch.object(
            sess.skill_msg_doc,
            "_append_auxiliary_entry",
            side_effect=RuntimeError("aux boom"),
        ):
            with self.assertRaisesRegex(RuntimeError, "aux boom"):
                sess.set_skill_msg_text(new_label, "测试")
        self.assertEqual(sess.skill_msg_doc.to_bytes(), doc_before)
        self.assertEqual(sess.skill_msg_doc.labels, labels_before)
        self.assertEqual(len(sess.skill_msg_doc.txt_entries), txt_len_before)
        self.assertNotIn(new_label, sess.skill_msg_doc.labels)
        self.assertEqual(sess.skill_msg_text(new_label), "")
        self.assertEqual(sess._skill_msgs, msgs_before)
        self.assertEqual(sess.all_skills, all_before)
        self.assertEqual((sess._skill_dirty, sess._skill_msg_dirty), dirty_before)
        self.assertEqual(sess._session_rev, rev_before)


def expect_edit_previews(case, *targets):
    """Adapt only impact dialogs in pre-existing GUI scenarios; never confirm deletion."""
    import mod_ref_ui as ui
    seen=[]
    def approve(dlg):
        case.assertIsInstance(dlg,ui.ImpactPreviewDialog)
        case.assertTrue(dlg.report.target.startswith(targets),dlg.report.target)
        case.assertTrue(dlg.report.impacted_hits)
        dlg.confirm.invoke()
        case.assertEqual(dlg.result,ui.GuardDecision("apply"))
        seen.append(dlg.report.target)
        return dlg.result
    errors = patch.object(ui.messagebox, "showerror", side_effect=AssertionError("unexpected edit error"))
    errors.start()
    case.addCleanup(errors.stop)
    intercept=patch.object(ui._GuardDialog,"show",approve)
    intercept.start()
    case.addCleanup(intercept.stop)
    case.addCleanup(lambda:case.assertTrue(seen,"预期出现修改影响确认框"))
