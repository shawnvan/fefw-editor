"""job_config_refs.py - Mixin for companion lookups, CC options, reverse refs, appearance, and skill-learn links."""
from __future__ import annotations

import re
from typing import Any

import gamedata_bin as gb
import mod_session_base as msb
from job_config_models import (
    CC_PROGRESS_CONDITIONS,
    CC_ROUTE_CONDITIONS,
    HERE,
    MASTERY_RANK_LABELS,
    REF_FIELDS,
    SHARED_CHOICE_FIELDS,
    SHARED_CHOICE_NONE,
    SKILL_ARRAY_FIELDS,
    WEAPON_APTITUDE_FIELDS,
    _CC_STATIC_LABELS,
)


class JobRefsLinksMixin:
    """Companion lookup caches, CC condition helpers, reverse references, appearance, and skill-learn indices."""

    def _ensure_fallback_skills(self) -> dict[str, tuple[str, str]]:
        if self._fallback_skills is None:
            self._fallback_skills = msb.load_fallback_skills_map(
                self.van_gd, self.mod_gd, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_skills

    def _ensure_fallback_items(self) -> dict[str, tuple[str, str, str, str]]:
        if self._fallback_items is None:
            import item_config as ic
            self._fallback_items = msb.load_fallback_items_map(
                self.van_gd, self.mod_gd, ic.classify_item, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_items

    def _ensure_fallback_persons(self) -> dict[str, str]:
        if self._fallback_persons is None:
            self._fallback_persons = msb.load_fallback_persons_map(
                self.van_gd, self.mod_gd, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_persons

    def _item_skill_companion_rev(self) -> Any:
        if self._item_skill_session is None:
            return ("disk", str(self.mod_gd or self.van_gd))
        return (
            "live",
            id(self._item_skill_session),
            int(getattr(self._item_skill_session, "_session_rev", 0)),
            int(getattr(self._item_skill_session, "_edit_seq", 0)),
        )

    def _ensure_skill_lookup_cache(self) -> None:
        rev = self._item_skill_companion_rev()
        if self._skill_lookup_cache_key == rev:
            return
        self._skill_name_cache = {}
        self._skill_help_cache = {}
        self._skill_row_by_sid = {}
        if self._item_skill_session is not None:
            st = self._item_skill_session.skill_table()
            if st is not None:
                self._skill_row_by_sid = {r.key: r for r in st.rows if r.key}
        self._skill_lookup_cache_key = rev

    def skill_name(self, sid: str) -> str:
        if not sid:
            return ""
        if self._item_skill_session is not None:
            self._ensure_skill_lookup_cache()
            cached = self._skill_name_cache.get(sid)
            if cached is not None:
                return cached
            val = str(self._item_skill_session.skill_name(sid))
            self._skill_name_cache[sid] = val
            return val
        return self._ensure_fallback_skills().get(sid, (sid.removeprefix("SID_"), ""))[0]

    def skill_help(self, sid: str) -> str:
        if not sid:
            return ""
        if self._item_skill_session is not None:
            self._ensure_skill_lookup_cache()
            if sid in self._skill_help_cache:
                return self._skill_help_cache[sid]
            srow = self._skill_row_by_sid.get(sid)
            if srow is not None and hasattr(self._item_skill_session, "skill_help_preview"):
                val = str(self._item_skill_session.skill_help_preview(srow) or "")
                self._skill_help_cache[sid] = val
                return val
            if hasattr(self._item_skill_session, "describe_skill"):
                desc = self._item_skill_session.describe_skill(sid)
                if isinstance(desc, dict) and "summary" in desc:
                    val = str(desc["summary"] or "")
                    self._skill_help_cache[sid] = val
                    return val
            val = self._ensure_fallback_skills().get(sid, ("", ""))[1]
            self._skill_help_cache[sid] = val
            return val
        return self._ensure_fallback_skills().get(sid, ("", ""))[1]

    def skill_picker_entries(self) -> list[tuple[str, str, str]]:
        if self._item_skill_session is not None and hasattr(self._item_skill_session, "all_skills"):
            return list(self._item_skill_session.all_skills)
        return [(sid, nm, hp) for sid, (nm, hp) in self._ensure_fallback_skills().items()]

    def item_name(self, iid: str) -> str:
        if not iid:
            return ""
        if self._item_skill_session is not None:
            return str(self._item_skill_session.item_name(iid))
        entry = self._ensure_fallback_items().get(iid)
        return entry[0] if entry is not None else iid.removeprefix("IID_")

    def item_help(self, iid: str) -> str:
        if not iid:
            return ""
        if self._item_skill_session is not None:
            irow = self._item_skill_session.find_item_row(iid)
            if irow is not None and hasattr(self._item_skill_session, "item_help_preview"):
                return str(self._item_skill_session.item_help_preview(irow) or "")
        entry = self._ensure_fallback_items().get(iid)
        return entry[1] if entry is not None else ""

    def item_picker_entries(self) -> list[tuple[str, str, str, str]]:
        if self._item_skill_session is not None and hasattr(self._item_skill_session, "item_picker_entries"):
            return list(self._item_skill_session.item_picker_entries())
        return [
            (iid, nm, fg, kl)
            for iid, (nm, _hp, fg, kl) in self._ensure_fallback_items().items()
            if iid and not iid.startswith(">") and iid != "IID_無し"
        ]

    def person_name(self, pid: str) -> str:
        if not pid:
            return ""
        if self._person_session is not None:
            return str(self._person_session.person_name(pid))
        return self._ensure_fallback_persons().get(pid, pid.removeprefix("PID_"))

    def person_picker_entries(self) -> list[tuple[str, str]]:
        if self._person_session is not None:
            tbl = self._person_session.person_table()
            return [(r.key, self._person_session.person_name(r.key)) for r in tbl.rows if r.key]
        return list(self._ensure_fallback_persons().items())

    def cc_condition_label(self, token: str) -> str:
        tok = str(token or "").strip()
        if not tok:
            return ""
        if tok in _CC_STATIC_LABELS:
            return _CC_STATIC_LABELS[tok]
        if tok.startswith("!") and tok[1:]:
            inner = self.cc_condition_label(tok[1:])
            return f"非{inner}" if inner != tok[1:] else tok
        prefix = "共有_兵種解放_"
        if tok.startswith(prefix):
            suffix = tok[len(prefix):]
            jid = f"JID_{suffix}"
            if self.find_job_row(jid) is not None:
                return f"兵种解放：{self.job_name(jid)}"
            return f"兵种解放：{suffix}"
        return tok

    def cc_condition_display(self, token: str) -> str:
        tok = str(token or "").strip()
        if not tok:
            return ""
        zh = self.cc_condition_label(tok)
        return f"{zh} ({tok})" if zh and zh != tok else tok

    def cc_condition_options(self, field: str) -> list[tuple[str, str, str]]:
        """Return ordered `(token, zh_label, category)` options for CC condition dropdowns."""
        by_cat: dict[str, list[str]] = {
            "兵种解放": [],
            "路线篇目": [k for k, _ in CC_ROUTE_CONDITIONS],
            "章节进度": [k for k, _ in CC_PROGRESS_CONDITIONS],
            "其他标记": [],
        }
        seen: set[str] = set(by_cat["路线篇目"]) | set(by_cat["章节进度"])

        def _collect_from(bf: gb.BinFile | None) -> None:
            if bf is None or not bf.tables:
                return
            for r in bf.tables[0].rows:
                for cf in ("CC必要条件", "CC秘匿条件"):
                    for grp in (r.values.get(cf) or []):
                        for raw_tok in grp:
                            tok = str(raw_tok or "").strip()
                            if not tok or tok in seen:
                                continue
                            seen.add(tok)
                            if tok.startswith("共有_兵種解放_"):
                                by_cat["兵种解放"].append(tok)
                            elif tok.endswith("篇"):
                                by_cat["路线篇目"].append(tok)
                            elif "部" in tok:
                                by_cat["章节进度"].append(tok)
                            else:
                                by_cat["其他标记"].append(tok)

        _collect_from(self.van_job)
        _collect_from(self.cur_job)
        by_cat["兵种解放"].sort(key=lambda t: (self.cc_condition_label(t), t))
        by_cat["其他标记"].sort()

        order = (
            ("兵种解放", "章节进度", "路线篇目", "其他标记")
            if field == "CC必要条件"
            else ("路线篇目", "章节进度", "兵种解放", "其他标记")
        )
        out: list[tuple[str, str, str]] = []
        for cat in order:
            for tok in by_cat[cat]:
                out.append((tok, self.cc_condition_label(tok), cat))
        return out

    def _person_companion_rev(self) -> Any:
        if self._person_session is None:
            return ("disk", str(self.mod_gd or self.van_gd))
        return (
            "live",
            id(self._person_session),
            int(getattr(self._person_session, "_session_rev", 0)),
            int(getattr(self._person_session, "_edit_seq", 0)),
        )

    def _get_cached_bin(self, rel_name: str, person_slot: str | None = None) -> gb.BinFile | None:
        if person_slot and self._person_session is not None:
            bf = self._person_session.cur_bins.get(person_slot)
            if bf is not None:
                return bf
        if rel_name in self._companion_bin_cache:
            return self._companion_bin_cache[rel_name]
        path = (self.mod_gd / rel_name) if (self.mod_gd and (self.mod_gd / rel_name).is_file()) else (self.van_gd / rel_name)
        bf = gb.read_bin(path) if path.is_file() else None
        self._companion_bin_cache[rel_name] = bf
        return bf

    def _ensure_char_links_index(self) -> dict[str, dict[str, list[tuple[str, str]]]]:
        rev = self._person_companion_rev()
        if self._char_links_cache_key == rev:
            return self._char_links_index

        index: dict[str, dict[str, list[tuple[str, str]]]] = {}

        def _bucket(j: str) -> dict[str, list[tuple[str, str]]]:
            b = index.get(j)
            if b is None:
                b = {
                    "default_job": [],
                    "pre_default": [],
                    "post_default": [],
                    "growth_list": [],
                    "auto_growth_judge": [],
                }
                index[j] = b
            return b

        pbf = self._get_cached_bin("Person.bin", person_slot="person")
        glid_to_pids: dict[str, list[str]] = {}
        if pbf is not None:
            pt = pbf.table("個人")
            if pt is not None:
                for pr in pt.rows:
                    if not pr.key:
                        continue
                    pnm = self.person_name(pr.key)
                    j0 = str(pr.values.get("兵種", "") or "")
                    if j0:
                        _bucket(j0)["default_job"].append((pr.key, pnm))
                    for jpre in (pr.values.get("前期デフォルト兵種", []) or []):
                        if jpre:
                            _bucket(str(jpre))["pre_default"].append((pr.key, pnm))
                    for jpost in (pr.values.get("後期デフォルト兵種", []) or []):
                        if jpost:
                            _bucket(str(jpost))["post_default"].append((pr.key, pnm))
                    glid = str(pr.values.get("成長リスト", "") or "")
                    if glid:
                        glid_to_pids.setdefault(glid, []).append(pr.key)

        gbf = self._get_cached_bin("Growth.bin", person_slot="growth")
        known_jids = {r.key for r in self.jobs_table().rows if r.key}
        tok_to_jid = {j.removeprefix("JID_"): j for j in known_jids}
        if gbf is not None:
            gl = gbf.table("成長リスト")
            if gl is not None:
                for grp in gl.groups:
                    matched_jids: set[str] = set()
                    for gr in grp.rows:
                        for v in gr.values.values():
                            if isinstance(v, str) and v:
                                if v in known_jids:
                                    matched_jids.add(v)
                                elif v in tok_to_jid:
                                    matched_jids.add(tok_to_jid[v])
                    if matched_jids:
                        pids = glid_to_pids.get(grp.name, [])
                        label = ", ".join(self.person_name(p) for p in pids[:3]) or grp.name
                        for mj in matched_jids:
                            _bucket(mj)["growth_list"].append((grp.name, label))
            ag = gbf.table("自動成長兵種判定")
            if ag is not None:
                for ar in ag.rows:
                    aj = str(ar.values.get("兵種", "") or "")
                    if aj:
                        lim = str(ar.values.get("限定対象", "") or "")
                        _bucket(aj)["auto_growth_judge"].append(
                            (ar.key or aj, self.person_name(lim) if lim else "通用")
                        )

        self._char_links_index = index
        self._char_links_cache_key = rev
        return index

    def _ensure_static_refs_index(self) -> dict[str, list[dict[str, str]]]:
        rev = self._person_companion_rev()
        if self._static_refs_cache_key == rev:
            return self._static_refs_by_token

        by_tok: dict[str, list[dict[str, str]]] = {}

        def _collect_tokens(val: Any, out: set[str], *, allow_aid: bool) -> None:
            if isinstance(val, str):
                if val.startswith("JID_") or (allow_aid and val.startswith("AID_")):
                    out.add(val)
            elif isinstance(val, list):
                for x in val:
                    _collect_tokens(x, out, allow_aid=allow_aid)

        scan_specs: tuple[tuple[str, str | None, bool], ...] = (
            ("JobIntro.bin", None, False),
            ("Costume.bin", "costume", False),
            ("Facility.bin", None, False),
            ("FacilityScene.bin", None, False),
            ("Replacement.bin", None, False),
            ("AssetTable.bin", "asset", True),
        )
        for fname, pslot, allow_aid in scan_specs:
            bf = self._get_cached_bin(fname, person_slot=pslot)
            if bf is None:
                continue
            for tbl in bf.tables:
                if tbl.kind == 1:
                    for idx, r in enumerate(tbl.rows):
                        seen_in_row: set[str] = set()
                        for k, v in r.values.items():
                            toks: set[str] = set()
                            _collect_tokens(v, toks, allow_aid=allow_aid)
                            for tok in toks:
                                if tok in seen_in_row:
                                    continue
                                seen_in_row.add(tok)
                                by_tok.setdefault(tok, []).append({
                                    "file": fname,
                                    "table": tbl.name,
                                    "key": r.key or f"#{idx}",
                                    "field": k,
                                    "detail": str(v)[:80],
                                    "target_mode": "browse",
                                })
                else:
                    for g in tbl.groups:
                        for idx, r in enumerate(g.rows):
                            seen_in_row = set()
                            for k, v in r.values.items():
                                toks = set()
                                _collect_tokens(v, toks, allow_aid=False)
                                for tok in toks:
                                    if tok in seen_in_row:
                                        continue
                                    seen_in_row.add(tok)
                                    by_tok.setdefault(tok, []).append({
                                        "file": fname,
                                        "table": f"{tbl.name}/{g.name}",
                                        "key": r.key or f"#{idx}",
                                        "field": k,
                                        "detail": str(v)[:80],
                                        "target_mode": "browse",
                                    })

        self._static_refs_by_token = by_tok
        self._static_refs_cache_key = rev
        return by_tok

    def find_job_character_links(self, jid: str) -> dict[str, list[tuple[str, str]]]:
        """O(1) cached lookup of character/growth links for `jid` plus live `CC禁止キャラ`."""
        row = self.find_job_row(jid)
        banned_pids = list(row.values.get("CC禁止キャラ", []) or []) if row else []
        idx_map = self._ensure_char_links_index()
        entry = idx_map.get(jid)
        return {
            "default_job": list(entry["default_job"]) if entry else [],
            "pre_default": list(entry["pre_default"]) if entry else [],
            "post_default": list(entry["post_default"]) if entry else [],
            "banned": [(pid, self.person_name(pid)) for pid in banned_pids],
            "growth_list": list(entry["growth_list"]) if entry else [],
            "auto_growth_judge": list(entry["auto_growth_judge"]) if entry else [],
        }

    def find_job_references(
        self,
        jid: str,
        *,
        char_links: dict[str, list[tuple[str, str]]] | None = None,
    ) -> list[dict[str, str]]:
        """Fast indexed lookup of cross-file references to `jid` (and its `アセットフラグ`)."""
        hits: list[dict[str, str]] = []
        row = self.find_job_row(jid)
        aid = str(row.values.get("アセットフラグ", "") or "") if row else ""
        # 1. Intra-table Job.bin refs
        for r in self.jobs_table().rows:
            for rf in REF_FIELDS:
                if str(r.values.get(rf, "") or "") == jid:
                    hits.append({
                        "file": "Job.bin",
                        "table": "兵種",
                        "key": r.key,
                        "field": rf,
                        "detail": f"{self.job_name(r.key)} ({r.key})",
                        "target_mode": "job_edit",
                    })
        # 2. Person.bin & Growth.bin (reuse provided char_links if already fetched)
        links = char_links if char_links is not None else self.find_job_character_links(jid)
        for cat_lbl, key_name in (
            ("默认兵种", "default_job"),
            ("前期默认兵种", "pre_default"),
            ("後期默认兵种", "post_default"),
        ):
            for pid, pnm in links[key_name]:
                hits.append({
                    "file": "Person.bin",
                    "table": "個人",
                    "key": pid,
                    "field": cat_lbl,
                    "detail": f"{pnm} ({pid})",
                    "target_mode": "person_edit",
                })
        for glid, lbl in links["growth_list"]:
            hits.append({
                "file": "Growth.bin",
                "table": "成長リスト",
                "key": glid,
                "field": "成长表",
                "detail": lbl,
                "target_mode": "person_edit",
            })
        for key, lbl in links["auto_growth_judge"]:
            hits.append({
                "file": "Growth.bin",
                "table": "自動成長兵種判定",
                "key": key,
                "field": "兵種",
                "detail": lbl,
                "target_mode": "browse",
            })
        # 3. Cached static cross-file index (strictly require AID_ prefix for asset-flag lookup)
        static_idx = self._ensure_static_refs_index()
        hits.extend(static_idx.get(jid, ()))
        if aid and aid.startswith("AID_") and aid != jid:
            hits.extend(static_idx.get(aid, ()))
        return hits

    @staticmethod
    def _flatten_cond_tokens(cond_val: Any) -> set[str]:
        out: set[str] = set()
        if isinstance(cond_val, list):
            for item in cond_val:
                if isinstance(item, list):
                    for tok in item:
                        if isinstance(tok, str) and tok:
                            out.add(tok)
                elif isinstance(item, str) and item:
                    out.add(item)
        elif isinstance(cond_val, str) and cond_val:
            out.add(cond_val)
        return out

    @staticmethod
    def _format_asset_cond(cond_val: Any, *, max_groups: int = 3) -> str:
        if not isinstance(cond_val, list) or not cond_val:
            return str(cond_val or "")
        parts: list[str] = []
        for grp in cond_val[:max_groups]:
            if isinstance(grp, list):
                parts.append(" + ".join(str(x) for x in grp if x))
            elif grp:
                parts.append(str(grp))
        extra = len(cond_val) - max_groups
        text = " | ".join(p for p in parts if p)
        if extra > 0:
            text += f"  (+{extra} 组)"
        return text

    def _ensure_appearance_index(self) -> dict[str, Any]:
        rev = self._person_companion_rev()
        if self._appearance_index_cache_key == rev and self._appearance_index is not None:
            return self._appearance_index

        # 1. AssetTable.bin :: アセットテーブル & アセット情報 (separate JID_ and AID_ indices)
        asset_by_jid: dict[str, list[dict[str, Any]]] = {}
        asset_by_aid: dict[str, list[dict[str, Any]]] = {}
        asset_info_keys: set[str] = set()
        at_bf = self._get_cached_bin("AssetTable.bin", person_slot="asset")
        if at_bf is not None:
            t_at = at_bf.table("アセットテーブル")
            if t_at is not None:
                for idx, r in enumerate(t_at.rows):
                    cond_val = r.values.get("条件")
                    toks = self._flatten_cond_tokens(cond_val)
                    jid_toks = [t for t in toks if t.startswith("JID_")]
                    aid_toks = [t for t in toks if t.startswith("AID_")]
                    if not jid_toks and not aid_toks:
                        continue
                    body = str(r.values.get("体モデル", "") or "")
                    phys = r.values.get("体格", 0)
                    head = str(r.values.get("頭モデル", "") or "")
                    hair = str(r.values.get("髪モデル", "") or "")
                    horse = str(r.values.get("馬モデル", "") or "")
                    h_eq = [
                        str(r.values.get(f, "") or "")
                        for f in ("馬衣装1", "馬衣装2")
                        if r.values.get(f)
                    ]
                    anims = [str(a) for a in (r.values.get("アニメ") or []) if a]
                    extras: list[str] = []
                    if head:
                        extras.append(f"头:{head}")
                    if hair:
                        extras.append(f"发:{hair}")
                    for lbl_e, fname_e in (
                        ("右", "右手"),
                        ("左", "左手"),
                        ("魔", "魔法"),
                        ("饰", "アクセサリ"),
                        ("音", "足音"),
                        ("材", "鎧(服)材質"),
                    ):
                        ev = r.values.get(fname_e)
                        if isinstance(ev, list):
                            ev_s = ",".join(str(x) for x in ev if x)
                        else:
                            ev_s = str(ev or "")
                        if ev_s:
                            extras.append(f"{lbl_e}:{ev_s}")
                    entry = {
                        "row_index": idx,
                        "cond_summary": self._format_asset_cond(cond_val),
                        "body_model": body,
                        "physique": int(phys) if isinstance(phys, int) else 0,
                        "horse_model": horse,
                        "horse_equip": " / ".join(h_eq),
                        "anims": anims,
                        "extra_summary": " · ".join(extras),
                    }
                    for tok in jid_toks:
                        asset_by_jid.setdefault(tok, []).append(entry)
                    for tok in aid_toks:
                        asset_by_aid.setdefault(tok, []).append(entry)
            t_ai = at_bf.table("アセット情報")
            if t_ai is not None:
                asset_info_keys = {r.key for r in t_ai.rows if r.key}

        # 2. AnimSet.bin :: AnimSet(バトル用)
        anim_rows: list[dict[str, Any]] = []
        anim_by_ab_pfx: dict[str, list[int]] = {}
        anim_by_jtok: dict[str, list[int]] = {}
        anim_bf = self._get_cached_bin("AnimSet.bin")
        if anim_bf is not None:
            t_ab = anim_bf.table("AnimSet(バトル用)")
            if t_ab is not None:
                _ab_re = re.compile(r"^(AB_[0-9A-Za-z]+)")
                _anim_pfx_re = re.compile(r"^(?:上級汎用|汎用|骨格大デフォルト|骨格大|デフォルト|ダンジョン)?(?:男|女)?")
                _anim_boundary_chars = set("男女素剣槍斧弓格黒白特短魔（(デ物騎歩重飛竜天戦下")
                known_jtoks = sorted(
                    {
                        r.key.removeprefix("JID_")
                        for r in self.jobs_table().rows
                        if r.key and r.key != "JID_無し" and len(r.key.removeprefix("JID_")) >= 2
                    },
                    key=len,
                    reverse=True,
                )
                key_motion_fields = ("IdleStart", "Attack1", "Special1", "WinNStart")
                for idx, r in enumerate(t_ab.rows):
                    nm = str(r.values.get("兵種名", "") or "")
                    if not nm:
                        continue
                    pfxs: set[str] = set()
                    non_empty = 0
                    explicit_clips: list[str] = []
                    for k, v in r.values.items():
                        if k == "兵種名" or not isinstance(v, str) or not v:
                            continue
                        non_empty += 1
                        m = _ab_re.match(v)
                        if m:
                            pfxs.add(m.group(1))
                        if k in key_motion_fields and v != "&" and not v.startswith("&"):
                            explicit_clips.append(f"{k}={v}")
                    if not explicit_clips:
                        for k, v in r.values.items():
                            if k != "兵種名" and isinstance(v, str) and v and not v.startswith("&"):
                                explicit_clips.append(f"{k}={v}")
                                if len(explicit_clips) >= 3:
                                    break
                    rec_idx = len(anim_rows)
                    anim_rows.append({
                        "row_index": idx,
                        "name": nm,
                        "slots": non_empty,
                        "ab_prefixes": sorted(pfxs),
                        "sample_motions": ", ".join(explicit_clips[:3]) or "(& 继承默认动作)",
                    })
                    for pfx in pfxs:
                        anim_by_ab_pfx.setdefault(pfx, []).append(rec_idx)
                    # Assign to at most one longest matching job token on strict token boundary
                    stripped = _anim_pfx_re.sub("", nm, count=1)
                    for jt in known_jtoks:
                        rest: str | None = None
                        if nm.startswith(jt):
                            rest = nm[len(jt):]
                        elif stripped.startswith(jt):
                            rest = stripped[len(jt):]
                        if rest is not None and (not rest or rest[0] in _anim_boundary_chars):
                            anim_by_jtok.setdefault(jt, []).append(rec_idx)
                            break

        # 3. Costume.bin :: 衣装制限
        costume_by_jid: dict[str, list[dict[str, Any]]] = {}
        costume_by_sid: dict[str, list[dict[str, Any]]] = {}
        cos_bf = self._get_cached_bin("Costume.bin", person_slot="costume")
        if cos_bf is not None:
            t_cos = cos_bf.table("衣装制限")
            if t_cos is not None:
                for idx, r in enumerate(t_cos.rows):
                    pid = str(r.values.get("禁止キャラ", "") or "")
                    cjid = str(r.values.get("禁止兵種", "") or "")
                    csid = str(r.values.get("禁止スキル", "") or "")
                    conds = [str(c) for c in (r.values.get("禁止条件") or []) if c]
                    rec = {
                        "row_index": idx,
                        "pid": pid,
                        "jid": cjid,
                        "sid": csid,
                        "conds": conds,
                    }
                    if cjid:
                        costume_by_jid.setdefault(cjid, []).append(rec)
                    if csid:
                        costume_by_sid.setdefault(csid, []).append(rec)

        self._appearance_index = {
            "has_asset_bin": at_bf is not None,
            "has_anim_bin": anim_bf is not None,
            "has_costume_bin": cos_bf is not None,
            "asset_by_jid": asset_by_jid,
            "asset_by_aid": asset_by_aid,
            "asset_info_keys": asset_info_keys,
            "anim_rows": anim_rows,
            "anim_by_ab_pfx": anim_by_ab_pfx,
            "anim_by_jtok": anim_by_jtok,
            "costume_by_jid": costume_by_jid,
            "costume_by_sid": costume_by_sid,
        }
        self._appearance_index_cache_key = rev
        return self._appearance_index

    def job_appearance_summary(
        self,
        jid: str,
        *,
        icon_name_override: str | None = None,
        asset_flag_override: str | None = None,
    ) -> dict[str, Any]:
        """Return cached appearance & resource rules for `jid` across AssetTable, AnimSet, and Costume."""
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"兵种不存在: {jid!r}")
        idx = self._ensure_appearance_index()
        icon_name = (
            str(icon_name_override).strip()
            if icon_name_override is not None
            else str(row.values.get("アイコン名", "") or "").strip()
        )
        asset_flag = (
            str(asset_flag_override).strip()
            if asset_flag_override is not None
            else str(row.values.get("アセットフラグ", "") or "").strip()
        )

        # 1. AssetTable rules (strictly separate JID_ vs AID_ lookup)
        by_row: dict[int, dict[str, Any]] = {}
        asset_rules: list[dict[str, Any]] = []
        jid_rule_rows: set[int] = set()
        aid_rule_rows: set[int] = set()
        aid_invalid_prefix = bool(asset_flag and not asset_flag.startswith("AID_"))
        lookup_pairs: list[tuple[str, str, dict[str, list[dict[str, Any]]], set[int]]] = [
            ("JID", jid, idx["asset_by_jid"], jid_rule_rows),
        ]
        if asset_flag and not aid_invalid_prefix:
            lookup_pairs.append(("アセットフラグ", asset_flag, idx["asset_by_aid"], aid_rule_rows))
        for via_lbl, tok, tok_map, bucket in lookup_pairs:
            if not tok:
                continue
            for entry in tok_map.get(tok, ()):
                ridx = entry["row_index"]
                bucket.add(ridx)
                if ridx in by_row:
                    if via_lbl not in by_row[ridx]["match_via"]:
                        by_row[ridx]["match_via"] += f" + {via_lbl}"
                else:
                    rec = dict(entry)
                    rec["match_via"] = via_lbl
                    by_row[ridx] = rec
                    asset_rules.append(rec)

        jid_rule_count = len(jid_rule_rows)
        aid_rule_count = len(aid_rule_rows)
        van_row = self._van_job_map.get(jid)
        van_asset_flag = str(van_row.values.get("アセットフラグ", "") or "").strip() if van_row is not None else ""
        aid_modified = bool(asset_flag != van_asset_flag)

        body_models = sorted({r["body_model"] for r in asset_rules if r["body_model"]})
        horse_models = sorted({r["horse_model"] for r in asset_rules if r["horse_model"]})
        anim_tokens = sorted({a for r in asset_rules for a in r["anims"] if a})

        # Check AssetTable :: アセット情報 hits for matched models
        ai_keys: set[str] = idx["asset_info_keys"]
        asset_info_hits: list[str] = []
        for mdl in body_models + horse_models:
            stem = re.sub(r"[^0-9A-Za-z_].*$", "", mdl).rstrip("#")
            for cand in (mdl, stem):
                if cand and cand in ai_keys and cand not in asset_info_hits:
                    asset_info_hits.append(cand)

        # 2. AnimSet(バトル用) rules: strict JID boundary match (never アイコン名), then AssetTable AB_ prefix matches
        _ab_re = re.compile(r"^(AB_[0-9A-Za-z]+)")
        jtok = jid.removeprefix("JID_")

        anim_seen: dict[int, dict[str, Any]] = {}
        anim_list: list[dict[str, Any]] = []
        for rec_i in idx["anim_by_jtok"].get(jtok, ()):
            rec = idx["anim_rows"][rec_i]
            out_r = dict(rec)
            out_r["match_via"] = "推断: 兵種名匹配"
            out_r["inferred"] = True
            anim_seen[rec["row_index"]] = out_r
            anim_list.append(out_r)

        ab_prefixes_from_at = sorted({
            m.group(1) for tok in anim_tokens if (m := _ab_re.match(tok))
        })
        anim_truncated = 0
        for pfx in ab_prefixes_from_at:
            hits_idx = idx["anim_by_ab_pfx"].get(pfx, ())
            # Avoid flooding generic AB_999MA/FA fallback rows when dozens of unrelated sets share it
            if len(hits_idx) > 25:
                anim_truncated += len(hits_idx)
                continue
            for rec_i in hits_idx:
                rec = idx["anim_rows"][rec_i]
                ridx = rec["row_index"]
                via_txt = f"推断: 动画前缀 {pfx}"
                if ridx in anim_seen:
                    if via_txt not in anim_seen[ridx]["match_via"]:
                        anim_seen[ridx]["match_via"] += f" / 动画前缀 {pfx}"
                else:
                    out_r = dict(rec)
                    out_r["match_via"] = via_txt
                    out_r["inferred"] = True
                    anim_seen[ridx] = out_r
                    anim_list.append(out_r)

        # 3. Costume.bin rules: direct 禁止兵種 + job's skills matching 禁止スキル
        job_sids: set[str] = set()
        for sf, _ in SKILL_ARRAY_FIELDS:
            job_sids.update(str(s) for s in (row.values.get(sf) or []) if s)

        costume_seen: set[int] = set()
        costume_list: list[dict[str, Any]] = []
        for rec in idx["costume_by_jid"].get(jid, ()):
            costume_seen.add(rec["row_index"])
            costume_list.append({
                **rec,
                "match_via": "禁止兵種",
                "person_label": f"{self.person_name(rec['pid'])} ({rec['pid']})" if rec["pid"] else "全角色",
                "skill_label": f"{self.skill_name(rec['sid'])} ({rec['sid']})" if rec["sid"] else "—",
                "cond_text": ", ".join(rec["conds"]) or "无条件",
            })
        for sid in sorted(job_sids):
            for rec in idx["costume_by_sid"].get(sid, ()):
                if rec["row_index"] in costume_seen:
                    continue
                costume_seen.add(rec["row_index"])
                costume_list.append({
                    **rec,
                    "match_via": f"关联技能 ({self.skill_name(sid)})",
                    "person_label": f"{self.person_name(rec['pid'])} ({rec['pid']})" if rec["pid"] else "全角色",
                    "skill_label": f"{self.skill_name(rec['sid'])} ({rec['sid']})" if rec["sid"] else "—",
                    "cond_text": ", ".join(rec["conds"]) or "无条件",
                })

        # 4. Completeness diagnostics
        dm, _exp = self.dismount_of(jid)
        partner = dm or self.mounted_of(jid)
        partner_info = (partner, self.job_name(partner)) if partner else None

        warnings: list[str] = []
        if jid != "JID_無し":
            if not icon_name:
                warnings.append("未设置图标名称 (アイコン名)")
            if not asset_flag:
                warnings.append("未设置资源标记 (アセットフラグ)")
            elif aid_invalid_prefix:
                warnings.append(f"资源标记「{asset_flag}」不符合原版 AID_ 前缀格式，未计入直接命中，实际效果待验证")
            elif aid_rule_count == 0 and aid_modified:
                warnings.append(f"资源标记「{asset_flag}」在 AssetTable.bin 中未直接命中，实际效果待验证")
            if not idx["has_asset_bin"]:
                warnings.append("未找到 AssetTable.bin，无法展示模型规则")
            elif not asset_rules:
                warnings.append("AssetTable.bin 未命中直接规则（可能继承通用或骑乘/下马形态外观）")
            if not idx["has_anim_bin"]:
                warnings.append("未找到 AnimSet.bin，无法展示战斗动作集")
            elif not anim_list and asset_rules:
                if anim_truncated:
                    warnings.append(f"该兵种使用通用动作前缀（匹配 {anim_truncated} 条通用动作集，已折叠）")
                else:
                    warnings.append("AnimSet.bin 未命中专属动作组（游戏将回退通用步兵/骑兵动作集）")

        summary_bits = [
            f"AssetTable {len(asset_rules)} 条 (JID {jid_rule_count} / 标记 {aid_rule_count})",
            f"AnimSet {len(anim_list)} 条（推断）" + (f" (+{anim_truncated} 通用折叠)" if anim_truncated else ""),
            f"Costume {len(costume_list)} 条",
        ]
        if body_models:
            summary_bits.append(f"体模型: {', '.join(body_models[:3])}{'…' if len(body_models) > 3 else ''}")
        if horse_models:
            summary_bits.append(f"坐骑模型: {', '.join(horse_models[:2])}")

        return {
            "jid": jid,
            "icon_name": icon_name,
            "asset_flag": asset_flag,
            "jid_rule_count": jid_rule_count,
            "aid_rule_count": aid_rule_count,
            "aid_modified": aid_modified,
            "asset_rules": asset_rules,
            "body_models": body_models,
            "horse_models": horse_models,
            "anim_tokens": anim_tokens,
            "asset_info_hits": asset_info_hits,
            "anim_sets": anim_list,
            "anim_truncated": anim_truncated,
            "costume_rules": costume_list,
            "partner": partner_info,
            "warnings": warnings,
            "summary_line": " · ".join(summary_bits),
        }

    def _ensure_skill_learn_index(self) -> dict[str, Any]:
        rev = self._person_companion_rev()
        if self._skill_learn_cache_key == rev and self._skill_learn_index is not None:
            return self._skill_learn_index

        gbf = self._get_cached_bin("Growth.bin", person_slot="growth")
        pbf = self._get_cached_bin("Person.bin", person_slot="person")
        wp_by_idx = {i: zh for i, _jp, zh, _cat in WEAPON_APTITUDE_FIELDS}

        groups_map: dict[str, list[dict[str, Any]]] = {}
        if gbf is not None:
            t_sk = gbf.table("技能習得")
            if t_sk is not None:
                for grp in t_sk.groups:
                    if not grp.name:
                        continue
                    items: list[dict[str, Any]] = []
                    for r in grp.rows:
                        sid = str(r.values.get("スキル", "") or "")
                        if not sid:
                            continue
                        lvl = int(r.values.get("レベル", 0) or 0)
                        stype = int(r.values.get("技能タイプ", 0) or 0)
                        srank = int(r.values.get("技能レベル", 0) or 0)
                        conds = [str(c) for c in (r.values.get("必要条件") or []) if c]
                        req_parts: list[str] = []
                        entry_kind = "normal"
                        if srank > 0:
                            rlbl = MASTERY_RANK_LABELS.get(srank, str(srank))
                            req_parts.append(f"{wp_by_idx.get(stype, f'类型{stype}')} {rlbl} ({srank})")
                        if lvl > 0:
                            req_parts.append(f"Lv.{lvl}")
                        if not req_parts:
                            if sid.startswith("SID_秘伝"):
                                entry_kind = "secret_book"
                                req_parts.append("秘传技能（特殊习得 · Lv0/技能0）")
                            else:
                                entry_kind = "special_unverified"
                                req_parts.append("特殊习得 / 条件未确认（Lv0/技能0）")
                        if conds:
                            req_parts.append("条件: " + ", ".join(conds))
                        items.append({
                            "group": grp.name,
                            "sid": sid,
                            "level": lvl,
                            "skill_type": stype,
                            "skill_type_zh": (
                                wp_by_idx.get(stype, f"类型 {stype}")
                                if srank > 0
                                else ("秘传技能" if entry_kind == "secret_book" else "等级 / 特殊习得")
                            ),
                            "skill_level": srank,
                            "skill_level_label": MASTERY_RANK_LABELS.get(srank, str(srank)) if srank > 0 else "—",
                            "entry_kind": entry_kind,
                            "conds": conds,
                            "req_text": " · ".join(req_parts),
                        })
                    groups_map[grp.name] = items

        pid_to_lids: dict[str, list[str]] = {}
        if pbf is not None:
            t_per = pbf.table("個人")
            if t_per is not None:
                for pr in t_per.rows:
                    if not pr.key:
                        continue
                    lids = [str(x) for x in (pr.values.get("技能習得") or []) if x]
                    if lids:
                        pid_to_lids[pr.key] = lids

        self._skill_learn_index = {
            "has_growth_bin": gbf is not None,
            "groups": groups_map,
            "pid_to_lids": pid_to_lids,
        }
        self._skill_learn_cache_key = rev
        return self._skill_learn_index

    def job_skill_learning_links(
        self,
        jid: str,
        *,
        include_char_entries: bool = True,
        include_generic_all: bool = True,
    ) -> dict[str, Any]:
        """Return `Growth.bin :: 技能習得` entries related to `jid`.

        In FEFW, `Growth.bin :: 技能習得` is structured by `LID_汎用` (weapon/class-aptitude proficiency
        unlocks indexed by `技能タイプ` 0..12) and per-character `LID_*` groups (linked via `Person.bin`).
        Separates usable proficiencies (`>= 0`), specialty bonuses (`> 0`), and CC/shared requirements.
        """
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"兵种不存在: {jid!r}")
        idx = self._ensure_skill_learn_index()
        groups_map: dict[str, list[dict[str, Any]]] = idx["groups"]
        pid_to_lids: dict[str, list[str]] = idx["pid_to_lids"]

        # Classify weapon/movement aptitude types: usable (>=0), specialty bonus (>0), CC req (>0), shared
        shared_types = {
            int(row.values.get(sf, SHARED_CHOICE_NONE))
            for sf in SHARED_CHOICE_FIELDS
            if int(row.values.get(sf, SHARED_CHOICE_NONE)) != SHARED_CHOICE_NONE
        }
        usable_type_ids: list[int] = []
        usable_type_names: list[str] = []
        specialty_type_ids: list[int] = []
        specialty_type_names: list[str] = []
        type_reasons: dict[int, str] = {}
        for tidx, jp, zh, _cat in WEAPON_APTITUDE_FIELDS:
            bonus_v = int(row.values.get(jp, -1))
            cc_v = int(row.values.get(f"{jp}#2", 0))
            is_shared = tidx in shared_types
            reasons: list[str] = []
            if bonus_v > 0:
                reasons.append(f"经验加成+{bonus_v}")
            elif bonus_v == 0:
                reasons.append("可用(0)")
            if cc_v > 0:
                reasons.append(f"转职要求 {MASTERY_RANK_LABELS.get(cc_v, str(cc_v))}")
            if is_shared:
                reasons.append("共享资质")
            if reasons:
                type_reasons[tidx] = " / ".join(reasons)
            if bonus_v >= 0:
                usable_type_ids.append(tidx)
                usable_type_names.append(zh)
            if bonus_v > 0 or cc_v > 0 or is_shared:
                specialty_type_ids.append(tidx)
                specialty_type_names.append(zh)

        usable_set = set(usable_type_ids)
        specialty_set = set(specialty_type_ids)

        def _enrich(item: dict[str, Any], source_label: str, *, match_reason: str = "") -> dict[str, Any]:
            sid = item["sid"]
            return {
                **item,
                "source_label": source_label,
                "match_reason": match_reason,
                "skill_name": self.skill_name(sid),
                "skill_help": self.skill_help(sid).replace("\n", " "),
            }

        generic_all_raw = groups_map.get("LID_汎用", [])
        generic_all_count = len(generic_all_raw)
        generic_matched: list[dict[str, Any]] = []
        generic_specialty: list[dict[str, Any]] = []
        generic_all: list[dict[str, Any]] = []
        for it in generic_all_raw:
            stype = it["skill_type"]
            is_usable_hit = it["skill_level"] > 0 and stype in usable_set
            is_spec_hit = it["skill_level"] > 0 and stype in specialty_set
            if is_usable_hit or is_spec_hit or include_generic_all:
                reason = type_reasons.get(stype, "") if (is_usable_hit or is_spec_hit) else ""
                src = f"通用 ({reason})" if reason else "通用资质 (LID_汎用)"
                enriched = _enrich(it, src, match_reason=reason)
                if include_generic_all:
                    generic_all.append(enriched)
                if is_usable_hit:
                    generic_matched.append(enriched)
                if is_spec_hit:
                    generic_specialty.append(enriched)

        # Linked characters via Person.bin (default / pre / post job) -> their non-generic LID_* groups
        char_links = self.find_job_character_links(jid)
        lid_users: dict[str, list[str]] = {}
        seen_pids: set[str] = set()
        for bucket in ("default_job", "pre_default", "post_default"):
            for pid, pnm in char_links.get(bucket, ()):
                if pid in seen_pids:
                    continue
                seen_pids.add(pid)
                for lid in pid_to_lids.get(pid, ()):
                    if lid in ("LID_汎用", "LID_無し"):
                        continue
                    lid_users.setdefault(lid, []).append(pnm)

        char_entries_count = sum(len(groups_map.get(lid, ())) for lid in lid_users)
        char_entries: list[dict[str, Any]] = []
        if include_char_entries:
            for lid, names in sorted(lid_users.items()):
                who = "、".join(names[:3]) + (f" 等{len(names)}人" if len(names) > 3 else "")
                src_lbl = f"{who} ({lid})"
                for it in groups_map.get(lid, ()):
                    char_entries.append(_enrich(it, src_lbl))

        if not idx["has_growth_bin"]:
            summary = "未找到 Growth.bin，无法展示技能习得联动"
        else:
            usable_txt = "、".join(usable_type_names) if usable_type_names else "无可用武器/资质"
            spec_txt = "、".join(specialty_type_names) if specialty_type_names else "无"
            summary = (
                f"可用资质: {usable_txt} · 擅长或转职要求: {spec_txt} · "
                f"通用习得 {len(generic_matched)}/{generic_all_count} 条 · "
                f"关联角色专属 {len(lid_users)} 组（{char_entries_count} 条）"
            )

        return {
            "jid": jid,
            "has_growth_bin": idx["has_growth_bin"],
            "active_type_ids": usable_type_ids,
            "active_type_names": usable_type_names,
            "usable_type_ids": usable_type_ids,
            "usable_type_names": usable_type_names,
            "specialty_type_ids": specialty_type_ids,
            "specialty_type_names": specialty_type_names,
            "type_reasons": type_reasons,
            "generic_matched": generic_matched,
            "generic_specialty": generic_specialty,
            "generic_all": generic_all,
            "generic_all_count": generic_all_count,
            "char_groups": sorted(lid_users.keys()),
            "char_entries": char_entries,
            "char_entries_count": char_entries_count,
            "summary": summary,
        }
