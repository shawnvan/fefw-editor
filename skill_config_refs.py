"""skill_config_refs.py - Skill reference extraction, protocol & reverse index."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import fefw_schema as schema
import gamedata_bin as gb

_SKILL_REF_FILES_SET = frozenset(schema.SKILL_REF_FILES_CORE)

_SKILL_REF_SPECS_BY_FILE: dict[str, dict[str, tuple[schema.FieldRefSpec, ...]]] = {}

for _spec in schema.MERGE_CONFIRMED_REF_SPECS:
    if _spec.target_kind != "SID" or _spec.file not in _SKILL_REF_FILES_SET:
        continue
    _by_tbl = _SKILL_REF_SPECS_BY_FILE.setdefault(_spec.file, {})
    _by_tbl[_spec.table] = _by_tbl.get(_spec.table, ()) + (_spec,)

def extract_bin_skill_refs(bf: gb.BinFile | None, fname: str) -> set[str]:
    """Return all non-empty skill SIDs referenced by a single `.bin` file."""
    if bf is None or fname not in _SKILL_REF_FILES_SET:
        return set()
    by_table = _SKILL_REF_SPECS_BY_FILE.get(fname)
    if not by_table:
        return set()
    refs: set[str] = set()
    for tbl_name, specs in by_table.items():
        tbl = bf.table(tbl_name)
        if tbl is None:
            continue
        if fname == "Person.bin":
            def _collect_nested_sids(val: Any) -> None:
                if isinstance(val, str):
                    if val and val != "SID_無し":
                        refs.add(val)
                elif isinstance(val, (list, tuple)):
                    for elem in val:
                        _collect_nested_sids(elem)

            for r in tbl.rows:
                for spec in specs:
                    _collect_nested_sids(r.values.get(spec.field))
        elif fname == "Growth.bin":
            rows = [r for grp in tbl.groups for r in grp.rows] if tbl.kind == 2 else tbl.rows
            for r in rows:
                for spec in specs:
                    sid = r.values.get(spec.field)
                    if sid and str(sid) != "SID_無し":
                        refs.add(str(sid))
        elif fname == "Costume.bin":
            for r in tbl.rows:
                for spec in specs:
                    sid = r.values.get(spec.field)
                    if sid and str(sid) != "SID_無し":
                        refs.add(str(sid))
        else:
            for r in tbl.rows:
                v = r.values
                for spec in specs:
                    if spec.value_kind == "scalar":
                        sid = v.get(spec.field)
                        if sid and (not spec.ignore_self_key or sid != r.key):
                            refs.add(str(sid))
                    elif spec.value_kind == "list1d":
                        for sid in (v.get(spec.field) or []):
                            if sid and (not spec.ignore_self_key or sid != r.key):
                                refs.add(str(sid))
                    elif spec.value_kind == "list2d":
                        for grp in (v.get(spec.field) or []):
                            if isinstance(grp, list):
                                for sid in grp:
                                    if sid and (not spec.ignore_self_key or sid != r.key):
                                        refs.add(str(sid))
    return refs

class _SkillRefSessionLike(Protocol):
    """Structural session contract required by `_build_skill_ref_index` and `find_skill_references`."""

    mod_gd: Path | None
    cur_bf: gb.BinFile | None
    cur_legion_bf: gb.BinFile | None
    cur_skill_bf: gb.BinFile | None
    _person_rows: dict[str, Any]
    _person_msgs: dict[str, str]
    _skill_ref_cache: dict[str, dict[str, list[tuple[str, str]]]]
    _skill_ref_cache_rev: Any

    def items_table(self) -> gb.Table | None: ...
    def legion_table(self) -> gb.Table | None: ...
    def skill_table(self) -> gb.Table | None: ...
    def skill_blessing_table(self) -> gb.Table | None: ...
    def item_name(self, iid: str) -> str: ...
    def legion_name(self, lid: str) -> str: ...
    def skill_name(self, sid: str) -> str: ...
    def skill_msg_text(self, label: str) -> str: ...

def _build_skill_ref_index(
    session: _SkillRefSessionLike,
    *,
    extra_gd_dir: Path | None = None,
    candidate_bins: dict[str, gb.BinFile] | None = None,
) -> dict[str, dict[str, list[tuple[str, str]]]]:
    """Build a lightweight reverse index of skill references across live + on-disk bins."""
    index: dict[str, dict[str, list[tuple[str, str]]]] = {}

    def _entry(sid: str) -> dict[str, list[tuple[str, str]]]:
        ent = index.get(sid)
        if ent is None:
            ent = {"items": [], "legions": [], "persons": [], "skills": [], "blessings": []}
            index[sid] = ent
        return ent

    mod_gd = getattr(session, "mod_gd", None)
    mod_gd_res = mod_gd.resolve() if (mod_gd is not None and mod_gd.is_dir()) else None
    gd_dirs: list[Path] = []
    seen_gd: set[Path] = set()
    for d in (mod_gd, extra_gd_dir):
        if d is not None and d.is_dir():
            rd = d.resolve()
            if rd not in seen_gd:
                seen_gd.add(rd)
                gd_dirs.append(d)

    base_shas: dict[str, str | None] = getattr(session, "_base_disk_sha", {})
    sha_fn = getattr(session, "_file_sha256_hex", None)

    def _disk_matches_session_baseline(fname: str) -> bool:
        if mod_gd is None or not base_shas or not callable(sha_fn):
            return False
        return sha_fn(mod_gd / fname) == base_shas.get(fname)

    def _will_session_save(fname: str) -> bool:
        if fname == "Item.bin":
            return bool(getattr(session, "_item_dirty", False)) and session.cur_bf is not None
        if fname == "Legion.bin":
            return bool(getattr(session, "_legion_dirty", False)) and session.cur_legion_bf is not None
        if fname == "Skill.bin":
            return bool(getattr(session, "_skill_dirty", False)) and session.cur_skill_bf is not None
        return False

    def _disk_bins(fname: str, *, session_owned: bool = False) -> list[gb.BinFile]:
        out: list[gb.BinFile] = []
        if candidate_bins and fname in candidate_bins:
            out.append(candidate_bins[fname])
        if candidate_bins is not None and fname in ("Item.bin", "Legion.bin", "Skill.bin"):
            # Target export checks provide explicit final candidate bins for this session's files
            return out
        skip_mod_gd = session_owned and _will_session_save(fname) and _disk_matches_session_baseline(fname)
        for gd in gd_dirs:
            if skip_mod_gd and mod_gd_res is not None and gd.resolve() == mod_gd_res:
                continue
            p = gd / fname
            if p.is_file():
                try:
                    out.append(gb.read_bin(p))
                except Exception:
                    pass
        return out

    def _append_grouped_hits(
        bucket: str,
        raw_hits: list[tuple[str, str, str]],
    ) -> None:
        # raw_hits items: (sid, row_key, label) -> merge labels preserving order without duplicates
        grouped: dict[tuple[str, str], list[str]] = {}
        for sid, rkey, lbl in raw_hits:
            lst = grouped.setdefault((sid, rkey), [])
            if lbl not in lst:
                lst.append(lbl)
        for (sid, rkey), labels in grouped.items():
            _entry(sid)[bucket].append((rkey, ", ".join(labels)))

    # 1. Item.bin (live session + external/unowned disk or candidate target)
    item_raw_hits: list[tuple[str, str, str]] = []
    item_tables = [session.items_table()]
    for bf in _disk_bins("Item.bin", session_owned=True):
        itbl = bf.table("アイテム")
        if itbl is not None:
            item_tables.append(itbl)
    for itbl in item_tables:
        if itbl is None:
            continue
        for r in itbl.rows:
            u_sid = r.values.get("使用スキル")
            if u_sid:
                item_raw_hits.append((str(u_sid), r.key, "使用战技"))
            for fld, lbl in (
                ("装備スキル", "装备特技"),
                ("所持スキル", "持有特技"),
                ("付与スキル", "赋予特技"),
                ("解除スキル", "解除特技"),
                ("必要スキル", "必要特技"),
                ("禁止スキル", "禁止特技"),
            ):
                for sid in (r.values.get(fld) or []):
                    if sid:
                        item_raw_hits.append((str(sid), r.key, lbl))
    _append_grouped_hits("items", item_raw_hits)

    # 2. Legion.bin (live session + external/unowned disk or candidate target)
    legion_raw_hits: list[tuple[str, str, str]] = []
    legion_tables = [session.legion_table()]
    for bf in _disk_bins("Legion.bin", session_owned=True):
        ltbl = bf.table("軍団兵")
        if ltbl is not None:
            legion_tables.append(ltbl)
    for ltbl in legion_tables:
        if ltbl is None:
            continue
        for r in ltbl.rows:
            g_sid = r.values.get("計略")
            if g_sid:
                legion_raw_hits.append((str(g_sid), r.key, "计略"))
            for sid in (r.values.get("追加スキル") or []):
                if sid:
                    legion_raw_hits.append((str(sid), r.key, "追加特技"))
    _append_grouped_hits("legions", legion_raw_hits)

    # 3. Person.bin (live companion sessions + on-disk)
    person_row_sources: list[dict[str, Any]] = []
    provider = getattr(session, "_live_companion_bins_provider", None)
    live_person_bfs: list[gb.BinFile] = []
    if callable(provider):
        try:
            live_bins, _ = provider()
            raw_live = live_bins.get("Person.bin")
            if isinstance(raw_live, (list, tuple)):
                live_person_bfs = [bf for bf in raw_live if bf is not None]
            elif raw_live is not None:
                live_person_bfs = [raw_live]
        except Exception:
            live_person_bfs = []
    if live_person_bfs:
        for live_bf in live_person_bfs:
            ptbl = live_bf.table("個人")
            if ptbl:
                person_row_sources.append({r.key: r for r in ptbl.rows if r.key})
    else:
        person_row_sources.append(session._person_rows)
    for bf in _disk_bins("Person.bin"):
        ptbl = bf.table("個人")
        if ptbl:
            person_row_sources.append({r.key: r for r in ptbl.rows if r.key})

    seen_person_hits: set[tuple[str, str]] = set()
    for p_rows in person_row_sources:
        for pid, prow in p_rows.items():
            for fld, lbl in (
                ("強制スキル", "强制特技"),
                ("除外スキル", "除外特技"),
                ("強制戦技", "强制战技"),
            ):
                for sid in (prow.values.get(fld) or []):
                    if not sid:
                        continue
                    sid_s = str(sid)
                    hit_key = (pid, f"{sid_s}:{lbl}")
                    if hit_key in seen_person_hits:
                        continue
                    seen_person_hits.add(hit_key)
                    _entry(sid_s)["persons"].append((pid, f"{prow.values.get('名前', '')}|{lbl}"))

    # 4. Skill.bin & 加護 (live session + external/unowned disk or candidate target)
    skill_raw_hits: list[tuple[str, str, str]] = []
    blessing_raw_hits: list[tuple[str, str, str, str]] = []
    skill_bins_tables = [(session.skill_table(), session.skill_blessing_table())]
    for bf in _disk_bins("Skill.bin", session_owned=True):
        skill_bins_tables.append((bf.table("スキル"), bf.table("加護")))
    for stbl, btbl in skill_bins_tables:
        if stbl is not None:
            for r in stbl.rows:
                v = r.values
                for fld, lbl in (("同時習得スキル", "同时习得"), ("付与効果スキル", "赋予效果")):
                    for sid in (v.get(fld) or []):
                        if sid and sid != r.key:
                            skill_raw_hits.append((str(sid), r.key, lbl))
                for fld, lbl in (
                    ("必要スキル", "必要特技"),
                    ("無効スキル", "无效特技"),
                    ("必要スキル#2", "必要特技#2"),
                    ("無効スキル#2", "无效特技#2"),
                ):
                    for grp in (v.get(fld) or []):
                        if isinstance(grp, list):
                            for sid in grp:
                                if sid and sid != r.key:
                                    skill_raw_hits.append((str(sid), r.key, lbl))
                for fld, lbl in (
                    ("強化スキル", "强化前身"),
                    ("バーストスキル", "爆发前身"),
                    ("耐性スキル", "耐性关联"),
                    ("増強無効化", "增强无效"),
                    ("継続行動条件", "持续条件"),
                    ("配置条件", "配置条件"),
                ):
                    sid = v.get(fld)
                    if sid and sid != r.key:
                        skill_raw_hits.append((str(sid), r.key, lbl))
        if btbl is not None:
            for r in btbl.rows:
                bname_lbl = str(r.values.get("名前", ""))
                for f, lbl in (("レベル１", "Lv.1"), ("レベル２", "Lv.2"), ("レベル３", "Lv.3")):
                    sid = r.values.get(f)
                    if sid:
                        blessing_raw_hits.append((str(sid), r.key, bname_lbl, lbl))

    _append_grouped_hits("skills", skill_raw_hits)
    blessing_grouped: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for sid, rkey, bname_lbl, lbl in blessing_raw_hits:
        bname_cur, lvls = blessing_grouped.setdefault((sid, rkey), (bname_lbl, []))
        if not bname_cur and bname_lbl:
            blessing_grouped[(sid, rkey)] = (bname_lbl, lvls)
        if lbl not in lvls:
            lvls.append(lbl)
    for (sid, rkey), (bname_lbl, lvls) in blessing_grouped.items():
        _entry(sid)["blessings"].append((rkey, f"{bname_lbl}|{', '.join(lvls)}"))

    return index

def find_skill_references(
    session: _SkillRefSessionLike,
    sid: str,
    *,
    extra_gd_dir: Path | None = None,
    candidate_bins: dict[str, gb.BinFile] | None = None,
) -> dict[str, list[str]]:
    """Find cross-references to a skill ID across Item.bin, Legion.bin, Person.bin, and Skill.bin."""
    empty: dict[str, list[str]] = {"items": [], "legions": [], "persons": [], "skills": [], "blessings": []}
    if not sid:
        return empty
    if candidate_bins is not None or extra_gd_dir is not None:
        index = _build_skill_ref_index(
            session,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )
    else:
        rev = getattr(session, "_session_rev", -1)
        live_rev = -1
        provider = getattr(session, "_live_companion_bins_provider", None)
        if callable(provider):
            try:
                _, live_rev = provider()
            except Exception:
                live_rev = -1

        def _dir_sigs(gd_dir: Path | None) -> tuple[tuple[str, int, int] | None, ...]:
            if gd_dir is None or not gd_dir.is_dir():
                return ()
            out: list[tuple[str, int, int] | None] = []
            for fn in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin"):
                fp = gd_dir / fn
                try:
                    if fp.is_file():
                        st = fp.stat()
                        out.append((fn, st.st_mtime_ns, st.st_size))
                    else:
                        out.append(None)
                except OSError:
                    out.append(None)
            return tuple(out)

        dirty_flags = (
            bool(getattr(session, "_item_dirty", False)),
            bool(getattr(session, "_legion_dirty", False)),
            bool(getattr(session, "_skill_dirty", False)),
        )
        cache_key = (rev, live_rev, dirty_flags, _dir_sigs(session.mod_gd))
        if getattr(session, "_skill_ref_cache_rev", None) != cache_key:
            session._skill_ref_cache = _build_skill_ref_index(session)
            session._skill_ref_cache_rev = cache_key
        index = session._skill_ref_cache
    ent = index.get(sid)
    if ent is None:
        return empty

    def _fmt_person(pid: str, meta: str) -> str:
        nlbl, _, fld_lbl = meta.partition("|")
        pname = session._person_msgs.get(nlbl, "") or pid
        return f"{pname} ({pid}) [{fld_lbl}]" if fld_lbl else f"{pname} ({pid})"

    return {
        "items": [f"{session.item_name(k)} ({k}) [{lbls}]" for k, lbls in ent["items"]],
        "legions": [f"{session.legion_name(k)} ({k}) [{lbls}]" for k, lbls in ent["legions"]],
        "persons": [_fmt_person(pid, meta) for pid, meta in ent["persons"]],
        "skills": [f"{session.skill_name(k)} ({k}) [{lbls}]" for k, lbls in ent["skills"]],
        "blessings": [
            f"{session.skill_msg_text(meta.split('|', 1)[0]) or k} ({k}) [{meta.split('|', 1)[1]}]"
            for k, meta in ent["blessings"]
        ],
    }
