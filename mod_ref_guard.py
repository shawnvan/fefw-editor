"""Read-only reference decisions shared by editor actions and final output validation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import mod_ref_index as idx
from mod_ref_index import TemplateKey, RefHit

MANAGED = {
    "Item.bin": {"アイテム", "店", "抽選"}, "Legion.bin": {"軍団兵"},
    "Skill.bin": {"スキル", "加護", "範囲"}, "Job.bin": {"兵種", "乗り物", "支援効果"},
    "Person.bin": {"個人"}, "Growth.bin": {"成長リスト", "技能習得"},
    "Costume.bin": {"衣装制限"}, "AssetTable.bin": {"アセットテーブル", "容姿情報"},
    "Profile.bin": {"プロフィール"}, "Reliance.bin": {"支援一覧", "支援会話"},
}


def is_managed_ref_location(file_rel, table, *, editable_dispos_stems=None):
    rel = file_rel.removeprefix("GameData/")
    if rel.startswith("Dispos/"):
        stem = Path(rel).stem
        return (table == "配置" and stem != "Dummy" and not stem.endswith("_Display")
                and (editable_dispos_stems is None or stem in editable_dispos_stems))
    return table in MANAGED.get(rel, ())


def managed_file(rel, stems):
    return rel in MANAGED or rel == "BattleField.bin" or is_managed_ref_location(
        rel, "配置", editable_dispos_stems=stems)


def _hit(edge, stems, shared=False):
    loc = (edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field)
    jump = idx._make_jump_target(*loc)
    readonly = not is_managed_ref_location(*loc[:2], editable_dispos_stems=stems)
    if readonly:
        jump = idx.RefJumpTarget("browse", "", "", *loc)
    label = f"{edge.file_rel}/{edge.table}/{edge.group or edge.row_key or ''} #{edge.row_idx}.{edge.field}"
    return RefHit(edge.target_id, "shared" if shared else "reverse", edge.table, edge.source_layer,
                  *loc, edge.value_preview, label, "", jump, readonly)


def _identity(hit):
    return (hit.file_rel, hit.table, hit.group, hit.row_key or hit.row_idx,
            hit.row_idx if hit.group or hit.file_rel.startswith(("Dispos/", "HubDispos/")) else None)


@dataclass(frozen=True)
class SharedTemplateAlert:
    template_key: TemplateKey
    field: str
    title: str
    other_users: tuple[RefHit, ...]
    total_users: int
    field_hit_count: int
    fork_supported: bool
    fork_blocked_reason: str
    fork_action: str
    severity: str = "warning"


def analyze_shared_templates(snapshot, owner_id="", *, template_key=None):
    keys = (template_key,) if template_key else snapshot.owner_templates.get(owner_id, ())
    alerts = []
    for key in sorted(keys, key=lambda k: (k.kind, k.template_id)):
        edges = snapshot.template_users.get(key, ())
        users = {_identity(e) for e in edges}
        if len(users) < 2:
            continue
        bound = [e for e in edges if owner_id and e.row_key == owner_id]
        field = (bound or edges)[0].field
        reason = ""
        if key.template_id in ("無し", "RID_無し"):
            reason = "只读占位组"
        elif key.kind not in ("msbt_label", "job_support", "person_growth_list"):
            reason = "该模板不支持自动创建副本"
        elif (len(bound) != 1 or bound[0].file_rel not in MANAGED
              or any(k != key and k.kind == key.kind and any(
                  e.row_key == owner_id and e.field == field for e in snapshot.template_users[k])
                  for k in snapshot.owner_templates.get(owner_id, ()))):
            reason = "当前条目未唯一绑定该模板"
        others = tuple(_hit(e, snapshot.playable_dispos, True) for e in edges if e not in bound)
        alerts.append(SharedTemplateAlert(key, field, f"{field} {key.template_id} · 共 {len(users)} 项",
                       others, len(users), len(edges), not reason, reason, key.kind if not reason else ""))
    return tuple(alerts)


@dataclass(frozen=True)
class ModifyImpactReport:
    target: str
    shared_alerts: tuple[SharedTemplateAlert, ...]
    impacted_hits: tuple[RefHit, ...]
    is_shared_mutation: bool

    @property
    def can_mute(self):
        return not self.is_shared_mutation

    @property
    def summary_counts(self):
        hits = self.impacted_hits
        return {"fields": len(hits), "objects": len({_identity(h) for h in hits}),
                "readonly": sum(h.is_readonly_or_dlc for h in hits),
                "categories": dict(Counter(h.category for h in hits))}


def _external(edges, target):
    definition = {"IID": ("Item.bin", "アイテム"), "SID": ("Skill.bin", "スキル"),
                  "PID": ("Person.bin", "個人"), "JID": ("Job.bin", "兵種"),
                  "LID": ("Legion.bin", "軍団兵")}.get(target.partition("_")[0])
    for e in edges:
        if e.row_key == target and (e.file_rel, e.table) == definition:
            continue
        yield e


def build_modify_impact_report(snapshot, owner_id, changed_fields=(), *, changed_text_fields=(),
                               template_keys=()):
    """Only *content* edits name a template. Binding changes are ordinary fields."""
    if not (changed_fields or changed_text_fields or template_keys):
        return ModifyImpactReport(owner_id, (), (), False)
    keys = set(template_keys)
    for key in snapshot.owner_templates.get(owner_id, ()):
        if key.kind == "msbt_label" and any(
                e.field in changed_text_fields and e.row_key == owner_id for e in snapshot.template_users[key]):
            keys.add(key)
    hits, alerts = [], []
    if changed_fields or changed_text_fields:
        hits.extend(_hit(e, snapshot.playable_dispos)
                    for e in _external(snapshot._refs_by_target.get(owner_id, ()), owner_id))
    for key in sorted(keys, key=lambda k: (k.kind, k.template_id)):
        if key.kind in ("job_support", "job_ride") and key.template_id in ("無し", "RID_無し"):
            raise ValueError("不能修改只读占位模板")
        key_alerts = analyze_shared_templates(snapshot, owner_id, template_key=key)
        alerts.extend(key_alerts)
        if key_alerts or not owner_id:
            hits.extend(_hit(e, snapshot.playable_dispos, True) for e in snapshot.template_users.get(key, ()))
        else:
            hits.extend(_hit(e, snapshot.playable_dispos, True)
                        for e in snapshot.template_users.get(key, ()) if e.row_key != owner_id)
    return ModifyImpactReport(owner_id or ", ".join(sorted(k.template_id for k in keys)), tuple(alerts),
                              tuple(dict.fromkeys(hits)), bool(alerts))


@dataclass(frozen=True)
class DeleteReport:
    target: str
    managed_blockers: tuple
    readonly_warnings: tuple
    unknown: tuple = ()
    scan_failed: bool = False

    def require_allowed(self, allow_readonly_refs=False):
        if self.scan_failed:
            raise ValueError("依赖扫描未完成")
        if self.managed_blockers:
            raise ValueError(f"{self.target} 仍被托管文件引用：{self.managed_blockers[0].label}")
        if (self.readonly_warnings or self.unknown) and not allow_readonly_refs:
            raise ValueError("存在只读引用或未扫描只读文件未知风险，需要二次确认")


def scan_issues(snapshot):
    if snapshot is None:
        raise ValueError("引用索引不可用")
    unknown = []
    for failure in snapshot.skipped_files:
        if failure.known_non_table:
            continue
        if managed_file(failure.file_rel, snapshot.playable_dispos):
            raise ValueError(f"托管文件解析失败：{failure.file_rel} {failure.reason}")
        unknown.append(f"未扫描只读文件未知风险：{failure.file_rel} {failure.reason}")
    return tuple(unknown)


def check_delete_dependencies(snapshot, target, *, support=False):
    unknown = scan_issues(snapshot)
    if support:
        edges = snapshot.template_users.get(TemplateKey("job_support", "Job.bin", "支援効果", target), ())
    else:
        edges = _external(snapshot._refs_by_target.get(target, ()), target)
    hits = tuple(_hit(e, snapshot.playable_dispos) for e in edges)
    return DeleteReport(target, tuple(h for h in hits if not h.is_readonly_or_dlc),
                        tuple(h for h in hits if h.is_readonly_or_dlc), unknown)


def delete_with_guard(session, snapshot, target, method, arg, *, allow_readonly_refs=False):
    """Uniform guarded delete, including the unchanged JobConfigSession API."""
    support = method == "delete_added_support_group"
    report = check_delete_dependencies(snapshot, target, support=support)
    report.require_allowed(allow_readonly_refs)
    if method == "delete_added_item_row":
        current = session.items_table().rows[arg].key
    elif method == "delete_added_skill_row":
        current = session.skill_table().rows[arg].key
    elif support or method == "delete_added_person":
        current = arg
    else:
        raise ValueError("不支持的删除类型")
    if current != target:
        raise ValueError("待删对象已变化")
    kwargs = {} if support else dict(ref_snapshot=snapshot, allow_readonly_refs=allow_readonly_refs)
    return getattr(session, method)(arg, **kwargs)


def guard_version(manager):
    sessions = manager._session_provider() if manager._session_provider else idx.LoadedSessionsSnapshot()
    attrs = ("_session_rev", "_edit_seq", "_file_revs", "_bin_revs", "_dirty_bins", "dirty_bins",
             "dirty_msgs", "dirty_bin", "dirty_msg", "_item_dirty", "_skill_dirty", "_legion_dirty",
             "_msg_dirty", "_skill_msg_dirty")
    versions = tuple((id(s), tuple(repr(getattr(s, k, None)) for k in attrs)) for s in vars(sessions).values())
    if not manager._van_gd or not manager._van_gd.is_dir():
        raise ValueError("未找到原版 GameData")
    files = [p for p, _ in manager._discover_disk_bins().values()]
    if not files:
        raise ValueError("GameData 中没有可检查的文件")
    if manager._mod_input_dir and not manager._mod_input_dir.is_dir():
        raise ValueError("当前 Mod 目录不可用")
    files.extend(p for name in idx.CORE_MSBT_NAMES if (p := manager._resolve_msbt_disk_path(name)[0]))
    stats = tuple(idx._file_stat_sig(p) for p in files)
    if None in stats:
        raise ValueError("索引文件不可读取或已移除")
    return (manager._van_gd, manager._mod_data_root, versions, stats)


def ensure_fresh_guard_snapshot(manager, *, expected=None):
    stamp = guard_version(manager)
    if expected is not None:
        if getattr(expected, "guard_version", None) != stamp or manager.snapshot is not expected:
            raise ValueError("确认期间数据已变化，请重新检查")
        scan_issues(expected)
        return expected
    snapshot = manager.snapshot
    if snapshot is None or getattr(snapshot, "guard_version", None) != stamp:
        manager._guard_disk_overlay = True
        try:
            snapshot = manager.refresh()
        finally:
            manager._guard_disk_overlay = False
        scan_issues(snapshot)
        if snapshot is not manager.snapshot or guard_version(manager) != stamp:
            raise ValueError("索引构建期间数据已变化，请重新检查")
        snapshot.guard_version = stamp
    scan_issues(snapshot)
    return snapshot


def allocate_unique_msbt_label(
    desired: str,
    rows,
    doc,
    *,
    prefix: str = "",
    extra_occupied=(),
    always_suffix: bool = False,
) -> str:
    """Return an ASCII MSBT label unused in both `doc.labels` and any row's 名前/ヘルプ binding."""
    occupied = set(doc.labels) if doc is not None else set()
    for r in rows:
        vals = getattr(r, "values", None) or {}
        for k in ("名前", "ヘルプ"):
            v = vals.get(k)
            if v:
                occupied.add(v)
    occupied.update(extra_occupied)
    cand = (desired or "").strip()
    if not always_suffix and cand and cand.isascii() and cand not in occupied:
        return cand
    base = cand if (cand and cand.isascii()) else f"{prefix}Text"
    n = 1
    while (label := f"{base}_Custom{n}") in occupied:
        n += 1
    return label


def fork_text(rows, doc, owner, field, initial_text, prefix):
    """Copy the original bytes, including invisible control codes. Never flatten a lossy edit."""
    import copy
    import msbt
    if field not in ("名前", "ヘルプ") or doc is None:
        raise ValueError("文本字段不支持或缺少文本包")
    row = rows[owner] if isinstance(owner, int) else next((r for r in rows if r.key == owner), None)
    old = row.values.get(field) if row else None
    if not old or old not in doc.labels:
        raise ValueError(f"原文本键不存在：{old}")
    blob = doc.txt_entries[doc.labels[old]]
    prefix += "H_" if field == "ヘルプ" else ""
    slug = old.removeprefix(prefix) if old.isascii() else "Text"
    label = allocate_unique_msbt_label(
        f"{prefix}{slug}", rows, doc, prefix=prefix, always_suffix=True
    )
    if initial_text is not None and initial_text != doc._decode_entry(blob, preserve_args=True):
        if doc.utf16:
            original = blob.decode("utf-16-le")
            if any(c in original for c in ("\x0e", "\x0f")):
                raise ValueError("含不可编辑的 UTF-16 控制码")
            blob = doc._encode_text(initial_text)
        else:
            segments = msbt.split_utf8_arg_segments(blob)
            if msbt.encode_utf8_arg_segments(segments) != blob:
                raise ValueError("原文本不能安全解码")
            blob = msbt.encode_utf8_arg_segments(msbt.update_segments_for_edited_text(
                segments, initial_text, default_encode_new_tags=False))
    trial = copy.deepcopy(doc)
    trial._set_blob(label, blob)
    trial.to_bytes()
    vars(doc).update(vars(trial))
    row.values[field] = label
    return label


def _clone_row_val(v):
    if isinstance(v, list):
        return [_clone_row_val(x) for x in v]
    if isinstance(v, dict):
        return {k: _clone_row_val(x) for k, x in v.items()}
    return v


def _clone_bin_file(bf):
    import gamedata_bin as gb
    if bf is None:
        return None
    tables = []
    for tbl in bf.tables:
        if tbl.kind == 1:
            rows = [gb.Row(r.key, r.idx, r.kind_flag, r.sub_flag, r.excel_row, r.extra_q3,
                           {k: _clone_row_val(v) for k, v in r.values.items()}, r.in_sheet_tbl)
                    for r in tbl.rows]
            groups = []
        else:
            rows = []
            groups = [gb.Group(g.name, g.idx, g.sub_flag, g.excel_row, g.extra_q3,
                               [gb.Row(r.key, r.idx, r.kind_flag, r.sub_flag, r.excel_row, r.extra_q3,
                                       {k: _clone_row_val(v) for k, v in r.values.items()}, r.in_sheet_tbl)
                                for r in g.rows])
                      for g in tbl.groups]
        tables.append(gb.Table(tbl.name, tbl.version, tbl.kind, tbl.row_size,
                               list(tbl.fields), rows, groups))
    return gb.BinFile(tables, bf.header_extra)


def _clone_msbt_doc(doc):
    import copy
    if doc is None:
        return None
    clone = copy.copy(doc)
    if hasattr(doc, "header") and isinstance(doc.header, bytearray):
        clone.header = bytearray(doc.header)
    if hasattr(doc, "sections"):
        clone.sections = [(tag, bytearray(body) if isinstance(body, (bytearray, list)) else body)
                          for tag, body in doc.sections]
    if hasattr(doc, "labels"):
        clone.labels = dict(doc.labels)
    if hasattr(doc, "txt_entries"):
        clone.txt_entries = list(doc.txt_entries)
    return clone


def _clone_row(r):
    import gamedata_bin as gb
    if r is None:
        return None
    return gb.Row(r.key, r.idx, r.kind_flag, r.sub_flag, r.excel_row, r.extra_q3,
                  {k: _clone_row_val(v) for k, v in r.values.items()}, r.in_sheet_tbl)


def working_copy(session):
    """Detach mutable edit state as one graph, retaining aliases between lookup maps and rows."""
    import copy
    clone = copy.copy(session)
    data = vars(session)
    for k in ("cur_bf", "cur_skill_bf", "cur_legion_bf", "cur_job"):
        if k in data:
            setattr(clone, k, _clone_bin_file(data[k]))
    if "cur_bins" in data and isinstance(data["cur_bins"], dict):
        clone.cur_bins = {bk: _clone_bin_file(bv) for bk, bv in data["cur_bins"].items()}
    # Complete MapConfigSession mutable-state isolation (keep _export_lock shared, terrain untouched).
    if "_cur_bins" in data and isinstance(data["_cur_bins"], dict):
        clone._cur_bins = {bk: _clone_bin_file(bv) for bk, bv in data["_cur_bins"].items()}
    if "_dirty_bins" in data and isinstance(data["_dirty_bins"], set):
        clone._dirty_bins = set(data["_dirty_bins"])
    if "_bin_revs" in data and isinstance(data["_bin_revs"], dict):
        clone._bin_revs = dict(data["_bin_revs"])
    if "_van_bins" in data and isinstance(data["_van_bins"], dict):
        clone._van_bins = dict(data["_van_bins"])
    if "_base_bins" in data and isinstance(data["_base_bins"], dict):
        clone._base_bins = dict(data["_base_bins"])
    for k in ("item_msg_doc", "skill_msg_doc", "cur_msg_doc"):
        if k in data:
            setattr(clone, k, _clone_msbt_doc(data[k]))
    if "msg_docs" in data and isinstance(data["msg_docs"], dict):
        clone.msg_docs = {mk: _clone_msbt_doc(mv) for mk, mv in data["msg_docs"].items()}
    # Rebuild row alias maps to point directly at the cloned BinFile rows.
    if "_rows" in data:
        itbl = getattr(clone, "cur_bf", None)
        itbl = itbl.table("アイテム") if itbl else None
        clone._rows = {r.key: r for r in itbl.rows if r.key} if itbl else {}
    if "_skill_rows" in data:
        orig_sk_bf = data.get("cur_skill_bf")
        orig_sk_tbl = orig_sk_bf.table("スキル") if orig_sk_bf else None
        orig_main_keys = {r.key for r in orig_sk_tbl.rows if r.key} if orig_sk_tbl else set()
        # Preserve read-only DLC skill entries (Skill_P0/Skill_P1) and SID_> filtering.
        rebuilt = {k: v for k, v in data["_skill_rows"].items() if k not in orig_main_keys}
        for _fn, dr in (data.get("_skill_dlc_rows") or ()):
            if dr.key and not dr.key.startswith("SID_>"):
                rebuilt[dr.key] = dr
        stbl = getattr(clone, "cur_skill_bf", None)
        stbl = stbl.table("スキル") if stbl else None
        if stbl is not None:
            for r in stbl.rows:
                if r.key and not r.key.startswith("SID_>"):
                    rebuilt[r.key] = r
        clone._skill_rows = rebuilt
    if "_skill_origin_cache" in data and isinstance(data["_skill_origin_cache"], dict):
        clone._skill_origin_cache = dict(data["_skill_origin_cache"])
    if "_skill_dep_rev_cache" in data:
        clone._skill_dep_rev_cache = None
    if "_cur_row_map" in data:
        jtbl = getattr(clone, "cur_job", None)
        jtbl = jtbl.table("兵種") if jtbl else None
        clone._cur_row_map = {r.key: r for r in jtbl.rows if r.key} if jtbl else {}
    for k in ("_removed_item_rows", "_removed_person_rows"):
        if k in data and isinstance(data[k], dict):
            setattr(clone, k, {rk: _clone_row(rv) for rk, rv in data[k].items()})
    for k in ("_skill_msgs", "_file_revs", "dirty_bins", "dirty_msgs", "staged_portraits", "forked_fid_sources"):
        if k in data and isinstance(data[k], dict):
            setattr(clone, k, {dk: _clone_row_val(dv) for dk, dv in data[k].items()})
    if "all_skills" in data and isinstance(data["all_skills"], list):
        clone.all_skills = list(data["all_skills"])
    for k in ("_deleted_skill_ids", "_deleted_item_ids", "_deleted_person_ids",
              "_created_msg_labels", "_known_skill_keys"):
        if k in data and isinstance(data[k], set):
            setattr(clone, k, set(data[k]))
    if "_edited_msg_labels" in data and isinstance(data["_edited_msg_labels"], dict):
        clone._edited_msg_labels = {lk: set(lv) for lk, lv in data["_edited_msg_labels"].items()}
    return clone


def fork_and_apply(session, operation, *, verify=None):
    """Run validation and all mutations on detached state. Publish only on success."""
    trial = working_copy(session)
    result = operation(trial)
    if verify:
        verify()
    vars(session).update(vars(trial))
    return result


_DISK_FRAG_CACHE: dict[tuple[str, tuple[str, int, int, int, int, int, bytes]], idx._FileFragment] = {}
_DISK_FRAG_CACHE_MAX = 1024


def deleted_dependencies(view, merged_map, deleted):
    """Walk the effective output once, using the same edge extractor as live indexing."""
    if not deleted:
        return [], []
    import gamedata_bin as gb
    paths = {p.removeprefix("GameData/") for p in merged_map if p.startswith("GameData/") and p.endswith(".bin")}
    for root in (view.van_gd, view.mod_gd):
        if root and root.is_dir():
            paths.update(p.relative_to(root).as_posix() for p in root.rglob("*.bin")
                         if not idx._is_ignored_bin_path(p))
    battle = view.resolve_bin("BattleField.bin")
    table = battle.table("戦場") if battle else None
    stems = {r.values.get("配置名") for r in table.rows} if table else None
    blockers, warnings = [], []
    for rel in sorted(paths - idx.KNOWN_NON_TABLE_BINS):
        try:
            in_merged = f"GameData/{rel}" in merged_map
            if not in_merged:
                disk_path = None
                if view.mod_gd is not None and (view.mod_gd / rel).is_file():
                    disk_path = view.mod_gd / rel
                elif (view.van_gd / rel).is_file():
                    disk_path = view.van_gd / rel
                fsig = idx._file_stat_sig(disk_path)
                if disk_path is None or fsig is None:
                    raise ValueError("文件不存在或不可读取")
                ckey = (rel, fsig)
                fragment = _DISK_FRAG_CACHE.get(ckey)
                if fragment is None:
                    bf = gb.read_bin(disk_path)
                    fragment = idx._extract_bin_fragment(rel, bf, "final", None)
                    if len(_DISK_FRAG_CACHE) >= _DISK_FRAG_CACHE_MAX:
                        _DISK_FRAG_CACHE.clear()
                    _DISK_FRAG_CACHE[ckey] = fragment
            else:
                bf = view.resolve_bin(rel)
                if bf is None:
                    raise ValueError("文件不存在")
                fragment = idx._extract_bin_fragment(rel, bf, "final", None)
        except Exception as exc:
            if managed_file(rel, stems):
                raise ValueError(f"托管文件解析失败 {rel}: {exc}") from exc
            warnings.append(f"高危：未扫描只读文件未知风险 {rel}: {exc}")
            continue
        for edge in fragment.refs:
            if edge.target_id in deleted:
                hit = _hit(edge, stems)
                msg = f"{edge.target_id} 仍被 {hit.label} 引用"
                if hit.is_readonly_or_dlc:
                    warnings.append("高危：只读文件断链 " + msg)
                else:
                    blockers.append(msg)
    return blockers, warnings


TEMPLATE_TABLES = {
    "job_support": ("Job.bin", "支援効果", "support_table"),
    "job_ride": ("Job.bin", "乗り物", "ride_table"),
    "person_growth_list": ("Growth.bin", "成長リスト", "growth_list_table"),
    "person_learnset": ("Growth.bin", "技能習得", "growth_learn_table"),
    "item_lottery": ("Item.bin", "抽選", "lottery_table"),
    "skill_range": ("Skill.bin", "範囲", "skill_range_table"),
}


def template_key(kind, token):
    return TemplateKey(kind, *TEMPLATE_TABLES[kind][:2], token)


def template_body(session, key):
    table = getattr(session, TEMPLATE_TABLES[key.kind][2])()
    if key.kind == "job_ride":
        return session.find_ride_row(key.template_id).values
    group = next((g for g in table.groups if g.name == key.template_id), None)
    return [r.values for r in group.rows] if group else None


def _entity(session, owner):
    if owner.startswith("IID_"):
        return session.find_item_row(owner), session.item_msg_doc, "item"
    if owner.startswith("SID_"):
        return session.find_editable_skill_row(owner), session.skill_msg_doc, "skill"
    if owner.startswith("JID_"):
        return session.find_job_row(owner), session.cur_msg_doc, "job"
    if owner.startswith("PID_"):
        return session.find_person_row(owner), session.msg_docs.get("person"), "person"
    if owner.startswith("LID_"):
        return session.find_legion_row(owner), None, "legion"
    return None, None, ""


def edit_report(snapshot, original, trial, owner, key=None):
    if key:
        changed = template_body(original, key) != template_body(trial, key)
        if changed and template_body(trial, key) is None and snapshot.template_users.get(key):
            raise ValueError("不能移除仍被引用的分组")
        return build_modify_impact_report(snapshot, owner, template_keys=(key,) if changed else ())
    row, doc, kind = _entity(original, owner)
    after, edited, _ = _entity(trial, owner)
    changed = row is None or row.values != after.values
    keys = set()
    if doc and edited:
        for field in ("名前", "ヘルプ"):
            label = after.values.get(field)
            if not label or label not in edited.labels:
                continue
            if label in doc.labels and doc.txt_entries[doc.labels[label]] == edited.txt_entries[edited.labels[label]]:
                continue
            changed = True
            file = f"Msg/CNzh/{kind.title()}.msbt.zst"
            table = {"item": "アイテム", "skill": "スキル", "person": "個人", "job": "兵種"}[kind]
            keys.add(TemplateKey("msbt_label", file, table, label))
    if kind == "person":
        import gamedata_bin as gb
        if trial.msg_docs.get("roster") and original.msg_docs["roster"].txt_entries != trial.msg_docs["roster"].txt_entries:
            changed = True
        for slot in ("asset", "profile", "reliance", "costume"):
            if trial.dirty_bins[slot]:
                diff_tables = gb.diff_bins(original.cur_bins[slot], trial.cur_bins[slot])["tables"]
                if diff_tables:
                    changed = True
                    if slot == "asset":
                        changed_tables = set(diff_tables.keys()) if isinstance(diff_tables, dict) else set()
                        want_kinds = set()
                        if "容姿情報" in changed_tables:
                            want_kinds.update(("appearance_fid", "spine_prefix"))
                        if "アセット情報" in changed_tables:
                            want_kinds.add("asset_flag")
                        if want_kinds:
                            keys.update(k for k in snapshot.owner_templates.get(owner, ())
                                        if k.kind in want_kinds)
    return build_modify_impact_report(snapshot, owner, ("row",) if changed else (), template_keys=keys)


def isolate_edits(original, trial, report):
    """Move validated trial edits to new keys/groups and restore the original shared bytes."""
    import copy
    owner = report.target
    if not report.shared_alerts or not all(a.fork_supported for a in report.shared_alerts):
        raise ValueError("没有唯一可绑定的副本目标")
    for alert in report.shared_alerts:
        key = alert.template_key
        old = key.template_id
        if key.kind == "msbt_label":
            row, doc, kind = _entity(trial, owner)
            before, base, _ = _entity(original, owner)
            if before.values.get(alert.field) != old or row.values.get(alert.field) != old:
                raise ValueError("文本绑定已变化")
            blob = doc.txt_entries[doc.labels[old]]
            raw = base.txt_entries[base.labels[old]]
            if not base.utf16:
                import msbt
                if msbt.encode_utf8_arg_segments(msbt.split_utf8_arg_segments(raw)) != raw:
                    raise ValueError("原文本含不可安全编辑的控制码")
            doc._set_blob(old, raw)
            new = getattr(trial, f"fork_{kind}_text_label")(owner, alert.field)
            doc._set_blob(new, blob)
            if kind == "skill":
                trial._skill_msgs[old] = original.skill_msg_text(old)
                trial._skill_msgs[new] = trial.skill_msg_text(new)
                trial._refresh_skill_cache_for_msbt_label(old)
                trial._refresh_skill_cache_entries((owner,))
            if kind == "job":
                trial._edited_msg_labels.setdefault(old, set()).discard(owner)
                trial._edited_msg_labels.setdefault(new, set()).add(owner)
                trial._recompute_dirty_flags()
            continue
        original_row = _entity(original, owner)[0]
        if not original_row or original_row.values.get(key.table) != old:
            raise ValueError("当前条目未绑定目标模板")
        table = TEMPLATE_TABLES[key.kind][2]
        groups = getattr(trial, table)().groups
        names = {g.name for g in groups}
        n = 1
        while (new := f"{old}_Custom{n}") in names:
            n += 1
        if key.kind == "job_support":
            trial.clone_support_group(old, new, assign_to_jid=owner)
        else:
            trial.clone_growth_list_group(old, new, assign_to_pid=owner)
        current = next(g for g in groups if g.name == old)
        current.rows = copy.deepcopy(next(g.rows for g in getattr(original, table)().groups if g.name == old))
        if key.kind == "job_support":
            trial._recompute_dirty_flags()
        return new
    return None
