"""skill_config.py - Skill.bin schema metadata, classification, range grids & cross-references."""
from __future__ import annotations

import copy
from pathlib import Path
import re
from typing import Any

import fefw_core as core
import gamedata_bin as gb
import msbt
from skill_config_models import (
    BLESSING_FIELD_ZH,
    CREST_CONDITION_MAP,
    SKILL_ACTION_LABELS,
    SKILL_ASSET_FIELDS,
    SKILL_COMBAT_FLAT_FIELDS,
    SKILL_COMBAT_MUL_FIELDS,
    SKILL_COMPARE_LABELS,
    SKILL_DISPLAY_BITS,
    SKILL_EFFECT_LABELS,
    SKILL_EFFECT_TARGET_LABELS,
    SKILL_FIELD_ZH,
    SKILL_FILTER_CATEGORIES,
    SKILL_GROWTH_STAT_FIELDS,
    SKILL_KIND_LABELS,
    SKILL_LINKED_2D_FIELDS,
    SKILL_LINKED_ARRAY_FIELDS,
    SKILL_LINKED_SINGLE_FIELDS,
    SKILL_RANGE_ZH,
    SKILL_SELECT_METHOD_LABELS,
    SKILL_SELECT_TARGET_LABELS,
    SKILL_STANCE_LABELS,
    SKILL_STAT_FLAT_FIELDS,
    SKILL_STAT_MUL_FIELDS,
    SKILL_SUB_STAT_FIELDS,
    SKILL_TARGET_LABELS,
    SKILL_TIMING_LABELS,
    SkillRowStatus,
    _ARG_TAG_RE,
    _BUILTIN_SKILL_ZH,
    _has_cjk,
    classify_skill,
    coerce_field_value,
    format_2d_skill_list,
    format_help_preview,
    parse_2d_skill_list,
)
from skill_config_refs import (
    _SKILL_REF_FILES_SET,
    _SKILL_REF_SPECS_BY_FILE,
    _SkillRefSessionLike,
    _build_skill_ref_index,
    extract_bin_skill_refs,
    find_skill_references,
)

def _decode_arg_text(doc: msbt.MsbtDocument, label: str) -> str:
    if not label or label not in doc.labels:
        return ""
    idx = doc.labels[label]
    if not (0 <= idx < len(doc.txt_entries)):
        return ""
    blob = doc.txt_entries[idx]
    if doc.utf16:
        return doc._decode_entry(blob).replace("\ue201", "～")
    try:
        return msbt._utf8_argument_template(blob).strip().replace("\ue201", "～")
    except ValueError:
        return doc._decode_entry(blob).replace("\ue201", "～")

def parse_range_grid(group: gb.Group) -> dict[str, Any]:
    """Summarize a `範囲` group (`RID_*`) into grid dimensions and cell matrix."""
    rows = [list(r.values.get("範囲", []) or []) for r in group.rows]
    height = len(rows)
    width = max((len(r) for r in rows), default=0)
    center: tuple[int, int] | None = None
    active_cells: list[tuple[int, int, int]] = []
    for y, r in enumerate(rows):
        for x, v in enumerate(r):
            iv = int(v)
            if iv == 1 and center is None:
                center = (x, y)
            if iv != 0:
                active_cells.append((x, y, iv))
    return {
        "name": group.name,
        "width": width,
        "height": height,
        "rows": rows,
        "center": center,
        "active_count": len(active_cells),
    }

class SkillSessionMixin:
    """Skill.bin / 範囲 / 加護 / Skill.msbt.zst session operations mixed into ItemConfigSession."""

    def _rebuild_skill_baseline_maps(self) -> None:
        vt = self.van_skill_bf.table("スキル") if self.van_skill_bf else None
        bt = self.base_skill_bf.table("スキル") if self.base_skill_bf else None
        self._van_skill_map = {r.key: (i, r) for i, r in enumerate(vt.rows)} if vt else {}
        self._base_skill_map = {r.key: (i, r) for i, r in enumerate(bt.rows)} if bt else {}

    def _rebuild_skill_origin_cache(self) -> None:
        cache: dict[str, str] = {}
        for key, (_bi, b_row) in self._base_skill_map.items():
            v_ent = self._van_skill_map.get(key)
            if v_ent is None:
                cache[key] = "mod_added"
                continue
            if v_ent[1].values != b_row.values and gb._row_diff(v_ent[1], b_row):
                cache[key] = "mod_modified"
                continue
            origin = "vanilla"
            if self._base_skill_msgs:
                for lbl_field in ("名前", "ヘルプ"):
                    lbl = str(b_row.values.get(lbl_field, ""))
                    if not lbl:
                        continue
                    if lbl in self._van_skill_msgs:
                        if lbl in self._base_skill_msgs and self._base_skill_msgs[lbl] != self._van_skill_msgs[lbl]:
                            origin = "mod_modified"
                            break
                    elif lbl in self._base_skill_msgs:
                        origin = "mod_modified"
                        break
            cache[key] = origin
        self._skill_origin_cache = cache

    def _load_skills(self) -> None:
        self._skill_msgs.clear()
        self._skill_msgs.update(self._van_skill_msgs)
        self._skill_msgs.update(self._base_skill_msgs)
        self._skill_rows.clear()
        self._skill_dlc_rows.clear()

        # Layer Skill_P0 / Skill_P1 for read-only reference, then main editable Skill.bin on top
        extra_bins: list[tuple[str, Path]] = []
        seen_paths: set[Path] = set()
        for fn in ("Skill_P0.bin", "Skill_P1.bin"):
            for gd in (self.mod_gd, self.van_gd):
                if gd and (gd / fn).is_file() and (gd / fn) not in seen_paths:
                    seen_paths.add(gd / fn)
                    extra_bins.append((fn, gd / fn))
                    break

        for fn, sb in extra_bins:
            tbl = gb.read_bin(sb).table("スキル")
            if tbl:
                for r in tbl.rows:
                    if r.key and not r.key.startswith("SID_>"):
                        self._skill_rows[r.key] = r
                        self._skill_dlc_rows.append((fn, r))

        if self.cur_skill_bf is not None:
            tbl = self.cur_skill_bf.table("スキル")
            if tbl:
                for r in tbl.rows:
                    if r.key and not r.key.startswith("SID_>"):
                        self._skill_rows[r.key] = r

        self._rebuild_skill_origin_cache()
        self._rebuild_all_skills_list()

    def _rebuild_all_skills_list(self) -> None:
        self.all_skills = []
        for sid in self._skill_rows:
            d = self.describe_skill(sid)
            if d:
                self.all_skills.append((sid, d["name"], d["summary"]))

    def _skill_dependents_map(self) -> dict[str, set[str]]:
        sig = (getattr(self, "_session_rev", 0), len(self._skill_rows))
        cached = getattr(self, "_skill_dep_rev_cache", None)
        if cached is not None and cached[0] == sig:
            return cached[1]
        rev: dict[str, set[str]] = {}
        for sid, row in self._skill_rows.items():
            if not sid or sid.startswith("SID_>"):
                continue
            vals = row.values
            for fn in ("付与効果スキル", "同時習得スキル"):
                for dep in (vals.get(fn) or ()):
                    if isinstance(dep, str) and dep:
                        rev.setdefault(dep, set()).add(sid)
            for grp in (vals.get("必要スキル") or ()):
                if isinstance(grp, (list, tuple)):
                    for dep in grp:
                        if isinstance(dep, str) and dep:
                            rev.setdefault(dep, set()).add(sid)
                elif isinstance(grp, str) and grp:
                    rev.setdefault(grp, set()).add(sid)
        self._skill_dep_rev_cache = (sig, rev)
        return rev

    def _refresh_skill_cache_entries(self, sids) -> None:
        seeds = [sid for sid in dict.fromkeys(sids) if sid and sid in self._skill_rows and not sid.startswith("SID_>")]
        if not seeds:
            return
        deps_map = self._skill_dependents_map()
        visited: set[str] = set()
        queue = list(seeds)
        targets: list[str] = []
        while queue:
            cur = queue.pop(0)
            if cur in visited or cur not in self._skill_rows or cur.startswith("SID_>"):
                continue
            visited.add(cur)
            targets.append(cur)
            for parent in deps_map.get(cur, ()):
                if parent not in visited:
                    queue.append(parent)
        idx_by_sid = {esid: i for i, (esid, _n, _s) in enumerate(self.all_skills)}
        for sid in targets:
            d = self.describe_skill(sid)
            if d is None:
                continue
            entry = (sid, d["name"], d["summary"])
            pos = idx_by_sid.get(sid)
            if pos is not None:
                self.all_skills[pos] = entry
            else:
                idx_by_sid[sid] = len(self.all_skills)
                self.all_skills.append(entry)

    def _refresh_skill_cache_for_msbt_label(self, label: str) -> None:
        if not label:
            return
        affected = [
            sid for sid, row in self._skill_rows.items()
            if row.values.get("名前") == label or row.values.get("ヘルプ") == label
        ]
        if affected:
            self._refresh_skill_cache_entries(affected)

    def skill_msg_text(self, label: str) -> str:
        if not label:
            return ""
        if self.skill_msg_doc is not None and label in self.skill_msg_doc.labels:
            return _decode_arg_text(self.skill_msg_doc, label)
        return self._van_skill_msgs.get(label) or self._skill_msgs.get(label, "")

    def set_skill_msg_text(self, label: str, text: str) -> None:
        from mod_ref_guard import _clone_msbt_doc
        orig_doc = _clone_msbt_doc(self.skill_msg_doc) if self.skill_msg_doc is not None else None
        orig_msgs = dict(self._skill_msgs)
        orig_all = list(self.all_skills)
        try:
            if not self._update_doc_msg_text(self.skill_msg_doc, self._van_skill_arg_labels, label, text):
                return
            self._skill_msgs[label] = text
            self._refresh_skill_cache_for_msbt_label(label)
        except BaseException:
            if orig_doc is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(orig_doc))
            self._skill_msgs = orig_msgs
            self.all_skills = orig_all
            raise
        self._skill_msg_dirty = True
        self._session_rev += 1

    def skill_name(self, sid: str, name_key: str = "") -> str:
        if not sid:
            return ""
        if not name_key and sid in self._skill_rows:
            name_key = str(self._skill_rows[sid].values.get("名前", ""))
        if name_key:
            txt = self.skill_msg_text(name_key)
            if txt:
                return txt

        base_sid = re.sub(r"\[＋[０-９0-9]+\]$", "", sid)
        if base_sid in _BUILTIN_SKILL_ZH:
            suffix = sid[len(base_sid):]
            return _BUILTIN_SKILL_ZH[base_sid] + suffix
        if base_sid.startswith("SID_G0_TH_WeaponGate_"):
            return f"纹章/武器共鸣条件 ({base_sid.removeprefix('SID_G0_TH_WeaponGate_')})"
        if base_sid.startswith("SID_G0_TH_WeaponEffect_Sacred"):
            return f"神圣武器纹章效果 ({base_sid.removeprefix('SID_G0_TH_WeaponEffect_')})"
        if base_sid.startswith("SID_G0_TH_LegionStats_"):
            return f"军团能力补正 ({base_sid.removeprefix('SID_G0_TH_LegionStats_')})"
        if base_sid.startswith("SID_G0_LightBowUnderworld"):
            return "光之弓冥魔强化"

        h = f"{core.id_hash(sid):08x}"
        zh = self._cn.get("skills", {}).get(h, "")
        if zh and _has_cjk(zh):
            return zh
        if sid in self._skill_msgs and self._skill_msgs[sid]:
            return self._skill_msgs[sid]

        cand_iid = "IID_" + sid.removeprefix("SID_")
        if self.find_item_row(cand_iid) is not None:
            return self.item_name(cand_iid)

        sr = self._skill_rows.get(sid)
        if sr is not None:
            hk = str(sr.values.get("ヘルプ", ""))
            ht = self._skill_msgs.get(hk, "")
            if ht:
                args = [str(x) for x in sr.values.get("引数0", [])]
                return format_help_preview(ht, args).rstrip("。")

        return sid.removeprefix("SID_")

    def _extract_skill_bonuses(self, row: gb.Row) -> dict[str, Any]:
        v = row.values
        stat_keys = [
            ("物攻", "物攻"), ("魔攻", "魔攻"), ("物防", "物防"), ("魔防", "魔防"),
            ("命中", "命中"), ("回避", "回避"), ("必殺", "必杀"), ("必避", "必避"),
            ("攻速", "攻速"), ("HP", "HP"), ("力", "力量"), ("魔力", "魔力"),
            ("技", "技巧"), ("速さ", "速度"), ("幸運", "幸运"), ("守備", "防守"),
            ("魔防#3", "魔防"), ("魅力", "魅力"), ("視界", "视界"), ("移動", "移动"),
        ]
        return {lbl: v[k] for k, lbl in stat_keys if v.get(k, 0)}

    def describe_skill(self, sid: str) -> dict[str, Any] | None:
        sr = self._skill_rows.get(sid)
        if sr is None:
            return None
        v = sr.values
        name = self.skill_name(sid, str(v.get("名前", "")))
        hkey = str(v.get("ヘルプ", ""))
        help_tmpl = self.skill_msg_text(hkey)
        args = [str(x) for x in v.get("引数0", [])]
        help_txt = format_help_preview(help_tmpl, args)
        bonuses = self._extract_skill_bonuses(sr)

        sub_sids = list(v.get("付与効果スキル", []) or []) + list(v.get("同時習得スキル", []) or [])
        sub_notes: list[str] = []
        for sub in sub_sids:
            sub_r = self._skill_rows.get(sub)
            if sub_r is None:
                continue
            sub_b = self._extract_skill_bonuses(sub_r)
            for bk, bv in sub_b.items():
                bonuses.setdefault(bk, bv)
            if not help_txt:
                shk = str(sub_r.values.get("ヘルプ", ""))
                sht = self.skill_msg_text(shk)
                if sht:
                    sargs = [str(x) for x in sub_r.values.get("引数0", [])]
                    help_txt = format_help_preview(sht, sargs)
            cyc = sub_r.values.get("周期", [])
            if cyc and sub_b:
                sub_notes.append(f"持续{cyc[0]}回合")

        rid = str(v.get("効果範囲", ""))
        range_zh = SKILL_RANGE_ZH.get(rid, rid)
        cost = v.get("耐久消費", 0)
        uses = v.get("回数", 0)
        rng = (v.get("内射程", 0), v.get("外射程", 0))
        arg1 = int(v.get("引数１", 0) or 0)
        comp = int(v.get("比較", 0) or 0)
        eff = int(v.get("効果", 0) or 0)
        eff_vals = list(v.get("値", []) or [])
        req_groups = list(v.get("必要スキル", []) or [])
        req_flat = [s for grp in req_groups for s in grp if s]

        cond_desc = ""
        crest_info: tuple[str, str] | None = None
        if arg1 == 2016:
            cond_desc = "无任何芙朵拉纹章时触发"
        elif arg1 in CREST_CONDITION_MAP:
            crest_info = CREST_CONDITION_MAP[arg1]
            cond_desc = f"需持有【{crest_info[1]}】(条件码 {arg1})"
        elif arg1 >= 1000:
            cond_desc = f"条件码 {arg1} (比较={comp})"

        eff_desc = ""
        if eff == 3 and eff_vals:
            eff_desc = f"射程+{eff_vals[0]}"
        elif eff == 9 and eff_vals:
            eff_desc = f"战后HP{eff_vals[0]}"
        elif eff == 10 and eff_vals:
            eff_desc = f"回合开始回复{eff_vals[0]}%HP"

        summary_parts: list[str] = []
        if help_txt:
            summary_parts.append(help_txt)
        if cond_desc:
            summary_parts.append(cond_desc)
        if req_flat:
            req_zh = ", ".join(self.skill_name(s) for s in req_flat)
            summary_parts.append(f"需装备/持有门控[{req_zh}]")
        if eff_desc:
            summary_parts.append(f"效果[{eff_desc}]")
        if bonuses:
            b_str = ", ".join(f"{k}{'+' if val > 0 else ''}{val}" for k, val in bonuses.items())
            summary_parts.append(f"数值[{b_str}]")
        if sub_notes:
            summary_parts.extend(sub_notes)
        meta_bits: list[str] = []
        if cost:
            meta_bits.append(f"消耗耐久{cost}")
        if uses:
            meta_bits.append(f"次数{uses}")
        if any(rng):
            meta_bits.append(f"射程{rng[0]}～{rng[1]}")
        elif range_zh:
            meta_bits.append(f"范围:{range_zh}")
        if meta_bits:
            summary_parts.append(" / ".join(meta_bits))

        return {
            "sid": sid,
            "name": name,
            "kind": v.get("種類", 0),
            "cost": cost,
            "uses": uses,
            "range": rng,
            "range_id": range_zh or rid,
            "arg1": arg1,
            "comp": comp,
            "crest_info": crest_info,
            "required_skills": req_groups,
            "effect_code": eff,
            "effect_vals": eff_vals,
            "bonuses": bonuses,
            "help": help_txt,
            "summary": "；".join(summary_parts) if summary_parts else "武器/特技内部条件标记",
        }

    def skill_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("スキル") if self.cur_skill_bf else None

    def skill_range_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("範囲") if self.cur_skill_bf else None

    def skill_blessing_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("加護") if self.cur_skill_bf else None

    def skill_motion_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("モーション") if self.cur_skill_bf else None

    def skill_dlc_rows(self) -> list[tuple[str, gb.Row]]:
        return list(self._skill_dlc_rows)

    def range_picker_ids(self) -> list[str]:
        rt = self.skill_range_table()
        return [g.name for g in rt.groups] if rt else []

    def skill_help_preview(self, row: gb.Row) -> str:
        hlabel = str(row.values.get("ヘルプ", ""))
        tmpl = self.skill_msg_text(hlabel)
        args = [str(x) for x in row.values.get("引数0", [])]
        return format_help_preview(tmpl, args)

    @staticmethod
    def skill_field_label(fname: str) -> str:
        return SKILL_FIELD_ZH.get(fname, fname)

    def vanilla_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._van_skill_map.get(sid)
        return ent[1] if ent else None

    def base_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._base_skill_map.get(sid)
        return ent[1] if ent else None

    def skill_row_status(self, row_idx: int) -> SkillRowStatus:
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载 Skill.bin")
        row = tbl.rows[row_idx]
        zh = self.skill_name(row.key, str(row.values.get("名前", "")))
        fg, kl = classify_skill(row.key, int(row.values.get("種類", 0) or 0))
        b_ent = self._base_skill_map.get(row.key)

        if b_ent is None:
            origin = "mod_added"
            session_edited = True
        else:
            origin = self._skill_origin_cache.get(row.key, "vanilla")
            session_edited = bool(b_ent[1].values != row.values and gb._row_diff(b_ent[1], row))

        if not session_edited and self.skill_msg_doc is not None:
            for lbl_field in ("名前", "ヘルプ"):
                lbl = str(row.values.get(lbl_field, ""))
                if lbl and self.skill_msg_text(lbl) != self._base_skill_msgs.get(lbl, ""):
                    session_edited = True
                    break

        return SkillRowStatus(
            row_idx=row_idx,
            key=row.key,
            zh_name=zh,
            filter_cat=fg,
            kind_label=kl,
            origin_status=origin,
            session_edited=session_edited,
        )

    def find_skill_references(
        self,
        sid: str,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
    ) -> dict[str, list[str]]:
        return find_skill_references(
            self,
            sid,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )

    def find_editable_skill_row(self, sid: str) -> gb.Row | None:
        tbl = self.skill_table()
        if tbl is None or not sid:
            return None
        return next((r for r in tbl.rows if r.key == sid), None)

    def find_shared_skill_text_users(self, label, field="名前"):
        return tuple(r.key for r in self.skill_table().rows if label and r.values.get(field) == label)

    def fork_skill_text_label(self, row_idx_or_sid, field="名前", *, initial_text=None):
        from mod_ref_guard import fork_text
        rows = self.skill_table().rows
        label = fork_text(rows, self.skill_msg_doc, row_idx_or_sid, field, initial_text, "MSID_")
        sid = rows[row_idx_or_sid].key if isinstance(row_idx_or_sid, int) else row_idx_or_sid
        self._skill_dirty = self._skill_msg_dirty = True
        self._skill_msgs[label] = self.skill_msg_text(label)
        self._refresh_skill_cache_entries((sid,))
        self._session_rev += 1
        return label

    def update_skill_row(
        self,
        sid: str,
        updates: dict[str, Any],
        *,
        name_zh: str | None = None,
        help_zh: str | None = None,
    ) -> None:
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载可编辑的 Skill.bin")
        row = next((r for r in tbl.rows if r.key == sid), None)
        if row is None:
            raise ValueError(f"Skill.bin 中未找到特技: {sid}")
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is None:
                continue
            coerced[fname] = coerce_field_value(fdef.ftype, raw_val)
        for fname, val in coerced.items():
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._skill_dirty = True
        if name_zh is not None:
            n_lbl = str(row.values.get("名前", ""))
            if n_lbl:
                self.set_skill_msg_text(n_lbl, name_zh)
        if help_zh is not None:
            h_lbl = str(row.values.get("ヘルプ", ""))
            if h_lbl:
                self.set_skill_msg_text(h_lbl, help_zh)
        self._skill_rows[sid] = row
        self._session_rev += 1
        self._refresh_skill_cache_entries((sid,))

    def clone_skill_row(
        self,
        src_idx: int,
        new_key: str,
        *,
        new_name_label: str = "",
        new_name_zh: str | None = None,
        new_help_label: str = "",
        new_help_zh: str | None = None,
    ) -> int:
        from mod_ref_guard import allocate_unique_msbt_label, _clone_msbt_doc
        new_key = new_key.strip()
        if not new_key:
            raise ValueError("新特技内部编号 (SID_*) 不能为空")
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载可编辑的 Skill.bin")
        if any(r.key == new_key for r in tbl.rows):
            raise ValueError(f"内部编号已存在: {new_key}")
        dlc_conflict = next((fn for fn, r in self._skill_dlc_rows if r.key == new_key), None)
        if dlc_conflict is not None:
            raise ValueError(f"内部编号与只读 DLC 文件 {dlc_conflict} 中的特技冲突: {new_key}")

        src = tbl.rows[src_idx]
        max_er = max((r.excel_row for r in tbl.rows), default=5)
        cloned = gb.Row(
            key=new_key,
            idx=len(tbl.rows),
            kind_flag=src.kind_flag,
            sub_flag=src.sub_flag,
            excel_row=max_er + 1,
            extra_q3=src.extra_q3,
            values=copy.deepcopy(src.values),
            in_sheet_tbl=True,
        )
        trial_doc = None
        doc_changed = False
        pending_msgs: dict[str, str] = {}
        allocated_labels: list[str] = []
        must_exist_labels: list[str] = []
        for field_name, raw_label, req_zh, prefix in (
            ("名前", new_name_label, new_name_zh, "MSID_"),
            ("ヘルプ", new_help_label, new_help_zh, "MSID_H_"),
        ):
            req_label = (raw_label or "").strip()
            if not req_label:
                continue
            if self.skill_msg_doc is None:
                raise ValueError("缺少 Skill.msbt.zst 文本包，无法绑定或创建独立文本键")
            src_lbl = str(src.values.get(field_name, "") or "")
            if req_zh is None:
                if req_label in self.skill_msg_doc.labels:
                    cloned.values[field_name] = req_label
                    must_exist_labels.append(req_label)
                    continue
                if src_lbl and src_lbl in self.skill_msg_doc.labels:
                    resolved = allocate_unique_msbt_label(
                        req_label,
                        tbl.rows,
                        self.skill_msg_doc,
                        prefix=prefix,
                        extra_occupied=allocated_labels,
                    )
                    cloned.values[field_name] = resolved
                    allocated_labels.append(resolved)
                    must_exist_labels.append(resolved)
                    if trial_doc is None:
                        trial_doc = _clone_msbt_doc(self.skill_msg_doc)
                    trial_doc._set_blob(resolved, self.skill_msg_doc.txt_entries[self.skill_msg_doc.labels[src_lbl]])
                    pending_msgs[resolved] = self.skill_msg_text(src_lbl)
                    doc_changed = True
                    continue
                raise ValueError(f"无法创建文本键 {req_label}：未提供文本且源文本键不存在")

            resolved = allocate_unique_msbt_label(
                req_label,
                tbl.rows,
                self.skill_msg_doc,
                prefix=prefix,
                extra_occupied=allocated_labels,
            )
            cloned.values[field_name] = resolved
            allocated_labels.append(resolved)
            must_exist_labels.append(resolved)
            if trial_doc is None:
                trial_doc = _clone_msbt_doc(self.skill_msg_doc)
            if (src_lbl and src_lbl in self.skill_msg_doc.labels
                    and req_zh == self.skill_msg_text(src_lbl)):
                trial_doc._set_blob(resolved, self.skill_msg_doc.txt_entries[self.skill_msg_doc.labels[src_lbl]])
                pending_msgs[resolved] = req_zh
                doc_changed = True
            elif self._update_doc_msg_text(trial_doc, self._van_skill_arg_labels, resolved, req_zh):
                pending_msgs[resolved] = req_zh
                doc_changed = True

        target_doc = trial_doc if trial_doc is not None else self.skill_msg_doc
        for lbl in must_exist_labels:
            if target_doc is None or lbl not in target_doc.labels:
                raise ValueError(f"新绑定的 MSBT 文本键不存在：{lbl}")
        if doc_changed and trial_doc is not None:
            trial_doc.to_bytes()

        # Snapshot pre-mutation state so any error (including describe_skill) rolls back cleanly.
        orig_doc_snap = _clone_msbt_doc(self.skill_msg_doc) if doc_changed and self.skill_msg_doc is not None else None
        orig_skill_msgs = dict(self._skill_msgs)
        orig_rows_len = len(tbl.rows)
        had_prev_row = new_key in self._skill_rows
        prev_row_val = self._skill_rows.get(new_key)
        orig_all_skills_len = len(self.all_skills)
        try:
            if doc_changed and trial_doc is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(trial_doc))
                self._skill_msgs.update(pending_msgs)
            tbl.rows.append(cloned)
            if not new_key.startswith("SID_>"):
                self._skill_rows[new_key] = cloned
            d = self.describe_skill(new_key)
            if d is not None:
                self.all_skills.append((new_key, d["name"], d["summary"]))
        except BaseException:
            if orig_doc_snap is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(orig_doc_snap))
            self._skill_msgs = orig_skill_msgs
            del tbl.rows[orig_rows_len:]
            if had_prev_row:
                self._skill_rows[new_key] = prev_row_val
            else:
                self._skill_rows.pop(new_key, None)
            del self.all_skills[orig_all_skills_len:]
            raise

        if doc_changed and trial_doc is not None and self.skill_msg_doc is not None:
            self._skill_msg_dirty = True
        self._deleted_skill_ids.discard(new_key)
        self._skill_dirty = True
        self._session_rev += 1
        return len(tbl.rows) - 1

    def revert_skill_row(self, row_idx: int, *, to_vanilla: bool = False) -> bool:
        tbl = self.skill_table()
        if tbl is None:
            return False
        row = tbl.rows[row_idx]
        src_map = self._van_skill_map if to_vanilla else self._base_skill_map
        ent = src_map.get(row.key)
        if ent is None:
            return False
        row.values = copy.deepcopy(ent[1].values)
        self._skill_rows[row.key] = row
        self._skill_dirty = True
        self._session_rev += 1
        self._rebuild_all_skills_list()
        return True

    @staticmethod
    def _val_contains_token(val: Any, token: str) -> bool:
        if isinstance(val, str):
            return val == token
        if isinstance(val, list):
            return any(SkillSessionMixin._val_contains_token(x, token) for x in val)
        return False

    def _find_skill_delete_blockers(
        self,
        sid: str,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
    ) -> list[str]:
        """Collect all cross-references to `sid` across live sessions, disk, and candidate outputs."""
        if not sid:
            return []
        refs: list[str] = []
        ref_map = self.find_skill_references(
            sid,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )
        for cat_lbl, key in (
            ("道具", "items"),
            ("军团兵", "legions"),
            ("角色", "persons"),
            ("特技", "skills"),
            ("加护", "blessings"),
        ):
            for desc in ref_map.get(key, ()):
                refs.append(f"[{cat_lbl}] {desc}")

        live_bins: dict[str, Any] = {}
        provider = getattr(self, "_live_companion_bins_provider", None)
        if callable(provider):
            try:
                live_bins, _live_rev = provider()
            except Exception:
                live_bins = {}

        gd_dirs: list[Path] = []
        seen_gd: set[Path] = set()
        for d in (self.mod_gd, extra_gd_dir):
            if d is not None and d.is_dir():
                rd = d.resolve()
                if rd not in seen_gd:
                    seen_gd.add(rd)
                    gd_dirs.append(d)

        seen_refs: set[str] = set(refs)
        for rel in ("Growth.bin", "Job.bin", "Costume.bin"):
            bf_list: list[gb.BinFile] = []
            if candidate_bins and rel in candidate_bins:
                bf_list.append(candidate_bins[rel])
            raw_live = live_bins.get(rel)
            if isinstance(raw_live, (list, tuple)):
                bf_list.extend(bf for bf in raw_live if bf is not None)
            elif raw_live is not None:
                bf_list.append(raw_live)
            for gd in gd_dirs:
                p = gd / rel
                if p.is_file():
                    try:
                        bf_list.append(gb.read_bin(p))
                    except Exception:
                        pass
            for bf in bf_list:
                for tbl in bf.tables:
                    if tbl.kind == 1:
                        for r_idx, r in enumerate(tbl.rows):
                            for fname, val in r.values.items():
                                if self._val_contains_token(val, sid):
                                    msg = f"[{rel}/{tbl.name}] {r.key or f'#{r_idx}'}.{fname}"
                                    if msg not in seen_refs:
                                        seen_refs.add(msg)
                                        refs.append(msg)
                    else:
                        for g in tbl.groups:
                            for r_idx, r in enumerate(g.rows):
                                for fname, val in r.values.items():
                                    if self._val_contains_token(val, sid):
                                        msg = f"[{rel}/{tbl.name}/{g.name}] #{r_idx}.{fname}"
                                        if msg not in seen_refs:
                                            seen_refs.add(msg)
                                            refs.append(msg)
        return refs

    def _validate_deleted_skills_before_persist(
        self,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
        extra_deleted_sids: set[str] | tuple[str, ...] = (),
        allow_target_skill_keys: set[str] | None = None,
    ) -> None:
        deleted_sids = set(self._deleted_skill_ids) | set(extra_deleted_sids)
        cur_keys: set[str] = set()
        if allow_target_skill_keys is not None:
            cur_keys = set(allow_target_skill_keys)
        elif self.cur_skill_bf is not None:
            ctbl = self.cur_skill_bf.table("スキル")
            if ctbl is not None:
                cur_keys = {r.key for r in ctbl.rows if r.key}
        if allow_target_skill_keys is None and self.base_skill_bf is not None and cur_keys:
            btbl = self.base_skill_bf.table("スキル")
            if btbl is not None:
                deleted_sids |= {r.key for r in btbl.rows if r.key and r.key not in cur_keys}
        deleted_sids -= cur_keys
        for sid in sorted(deleted_sids):
            refs = self._find_skill_delete_blockers(
                sid,
                extra_gd_dir=extra_gd_dir,
                candidate_bins=candidate_bins,
            )
            if refs:
                preview = "\n".join(f"• {r}" for r in refs[:8])
                tail = f"\n…等共 {len(refs)} 处引用" if len(refs) > 8 else ""
                raise ValueError(f"特技 {sid} 仍被以下 {len(refs)} 处引用，已中止保存/导出：\n{preview}{tail}")

    def _validate_saved_refs_against_target_skills(
        self,
        written_bins: dict[str, gb.BinFile],
        target_skill_bf: gb.BinFile | None,
    ) -> None:
        if target_skill_bf is None:
            return
        stbl = target_skill_bf.table("スキル")
        if stbl is None:
            return
        target_skill_keys = {r.key for r in stbl.rows if r.key}
        base_skill_bf = self.base_skill_bf or self.van_skill_bf
        base_sk_tbl = base_skill_bf.table("スキル") if base_skill_bf is not None else None
        base_skill_keys = {r.key for r in base_sk_tbl.rows if r.key} if base_sk_tbl is not None else set()
        van_sk_tbl = self.van_skill_bf.table("スキル") if self.van_skill_bf is not None else None
        van_skill_keys = {r.key for r in van_sk_tbl.rows if r.key} if van_sk_tbl is not None else set()
        cur_sk_tbl = self.cur_skill_bf.table("スキル") if self.cur_skill_bf is not None else None
        cur_skill_keys = {r.key for r in cur_sk_tbl.rows if r.key} if cur_sk_tbl is not None else set()
        known_skill_keys = base_skill_keys | van_skill_keys | cur_skill_keys
        for fname, out_bf in written_bins.items():
            out_refs = extract_bin_skill_refs(out_bf, fname)
            missing_now = sorted((out_refs & known_skill_keys) - target_skill_keys)
            if missing_now:
                raise ValueError(
                    f"无法保存 {fname}：引用的特技 {', '.join(missing_now[:5])} 在目标 Skill.bin 中不存在（可能已被其他会话删除）"
                )

    def delete_added_skill_row(self, row_idx: int, *, ref_snapshot=None, allow_readonly_refs=False) -> bool:
        tbl = self.skill_table()
        if tbl is None:
            return False
        row = tbl.rows[row_idx]
        if row.key in self._van_skill_map:
            raise ValueError("不能删除原版 Skill.bin 固有条目（会破坏原生行索引）")
        van_tbl = self.van_skill_bf.table("スキル") if self.van_skill_bf else None
        if van_tbl and row_idx < len(van_tbl.rows):
            raise ValueError("不能删除原版行位置内的条目")
        if ref_snapshot is not None:
            from mod_ref_guard import check_delete_dependencies
            check_delete_dependencies(ref_snapshot, row.key).require_allowed(allow_readonly_refs)
            refs = []
        else:
            refs = self._find_skill_delete_blockers(row.key)
        if refs:
            preview = "\n".join(f"• {r}" for r in refs[:8])
            tail = f"\n…等共 {len(refs)} 处引用" if len(refs) > 8 else ""
            raise ValueError(f"特技 {row.key} 仍被以下 {len(refs)} 处引用，请先解除引用后再删除：\n{preview}{tail}")
        self._deleted_skill_ids.add(row.key)
        tbl.rows.pop(row_idx)
        for i in range(row_idx, len(tbl.rows)):
            tbl.rows[i].idx = i
        self._skill_rows.pop(row.key, None)
        self._skill_dirty = True
        self._session_rev += 1
        self.all_skills = [x for x in self.all_skills if x[0] != row.key]
        return True

    def update_blessing_row(self, key: str, updates: dict[str, Any]) -> None:
        tbl = self.skill_blessing_table()
        if tbl is None:
            raise ValueError("Skill.bin 缺少 加護 表")
        row = next((r for r in tbl.rows if r.key == key), None)
        if row is None:
            raise ValueError(f"加護 表中未找到: {key}")
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is not None:
                coerced[fname] = coerce_field_value(fdef.ftype, raw_val)
        for fname, val in coerced.items():
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._skill_dirty = True
        self._session_rev += 1

    def update_range_group(self, group_name: str, grid_rows: list[list[int]]) -> None:
        tbl = self.skill_range_table()
        if tbl is None:
            raise ValueError("Skill.bin 缺少 範囲 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"範囲 表中未找到分组: {group_name}")
        norm_rows = [[coerce_field_value("u8", cell) for cell in r] for r in grid_rows]
        if not norm_rows:
            raise ValueError("范围矩阵至少需要 1 行")
        old_rows = [list(r.values.get("範囲", []) or []) for r in grp.rows]
        if old_rows == norm_rows:
            return
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_grp_rows: list[gb.Row] = []
        for idx, rvals in enumerate(norm_rows):
            if idx < len(grp.rows):
                r = grp.rows[idx]
                r.idx = idx
                r.values["範囲"] = rvals
                new_grp_rows.append(r)
            else:
                new_grp_rows.append(
                    gb.Row(
                        key=grp.name,
                        idx=idx,
                        kind_flag=1,
                        sub_flag=1,
                        excel_row=max_er + 1 + (idx - len(grp.rows)),
                        extra_q3=0,
                        values={"範囲": rvals},
                        in_sheet_tbl=True,
                    )
                )
        grp.rows = new_grp_rows
        self._skill_dirty = True
        self._session_rev += 1

    def set_creator_range_unlocked(self, unlocked: bool, *, crest_cond_id: int = 2051) -> None:
        cr = self.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
        if cr is None:
            raise ValueError("未找到 SID_G0_TH_WeaponEffect_CreatorRange")
        if unlocked:
            self.update_skill_row("SID_G0_TH_WeaponEffect_CreatorRange", {"引数１": 0, "比較": 0})
        else:
            self.update_skill_row("SID_G0_TH_WeaponEffect_CreatorRange", {"引数１": crest_cond_id, "比較": 1})
