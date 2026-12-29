"""person_config_appearance.py - AssetTable rule sharing, FID resolution, and appearance mixin."""
from __future__ import annotations

import copy
from typing import Any

import gamedata_bin as gb
import item_config as ic
import mod_session_base as msb
from person_config_models import parse_rgba_hex


class PersonAppearanceMixin:
    """AssetTable.bin rule/appearance resolution, sharing analysis, and model catalog helpers."""

    def model_owner_pids(self) -> dict[str, dict[str, list[tuple[str, str, str]]]]:
        """Map body/head/hair/voice/face IDs to representative `(pid, name_zh, fid_key)` tuples."""
        # Reverse-index AID/PID tokens -> (pid, Chinese person name, priority)
        token_owner: dict[str, tuple[str, str, int]] = {}
        for r in self.person_table().rows:
            if not r.key or r.key.startswith("PID_EN_"):
                continue
            pname = self.person_name(r.key)
            serial = int(r.values.get("通し番号", 0) or 0)
            prio = 2 if serial > 0 else 1
            cur = token_owner.get(r.key)
            if cur is None or prio > cur[2]:
                token_owner[r.key] = (r.key, pname, prio)
            for tok in str(r.values.get("アセットフラグ", "")).split(","):
                t = tok.strip()
                if not t:
                    continue
                cur = token_owner.get(t)
                if cur is None or prio > cur[2]:
                    token_owner[t] = (r.key, pname, prio)

        # Resolve primary FID per person for quick thumbnail lookup
        pid_fid: dict[str, str] = {}
        raw_buckets: dict[str, dict[str, list[tuple[int, str, str]]]] = {
            "body": {},
            "head": {},
            "hair": {},
            "voice": {},
            "face": {},
        }
        app_owners: dict[str, list[tuple[int, str, str]]] = {}

        def _add_entry(
            target: dict[str, list[tuple[int, str, str]]],
            key: str,
            rank: int,
            pid: str,
            pname: str,
        ) -> None:
            lst = target.setdefault(key, [])
            for idx, (old_r, old_pid, _old_name) in enumerate(lst):
                if old_pid == pid:
                    if rank < old_r:
                        lst[idx] = (rank, pid, pname)
                    return
            lst.append((rank, pid, pname))

        for r in self.asset_rules_table().rows:
            conds = r.values.get("条件") or []
            matched_owners: list[tuple[int, str, str]] = []
            for cl in conds:
                has_job = any(t.startswith("JID_") for t in cl)
                has_part3 = "3部" in cl
                has_default = "デフォルト衣装" in cl
                for tok in cl:
                    info = token_owner.get(tok)
                    if info is None:
                        continue
                    pid, pname, prio = info
                    # Lower rank = better representative owner
                    if len(cl) == 1:
                        rank = 0
                    elif has_default and not has_part3 and not has_job:
                        rank = 1
                    elif not has_job and not has_part3:
                        rank = 2
                    elif not has_job:
                        rank = 3
                    else:
                        rank = 4
                    if prio < 2:
                        rank += 10
                    matched_owners.append((rank, pid, pname))
            if not matched_owners:
                continue
            for field, bucket in (("体モデル", "body"), ("頭モデル", "head"), ("髪モデル", "hair")):
                val = str(r.values.get(field, ""))
                if val:
                    for rank, pid, pname in matched_owners:
                        _add_entry(raw_buckets[bucket], val, rank, pid, pname)
            app_ref = str(r.values.get("容姿", ""))
            if app_ref:
                fid_norm = app_ref if app_ref.startswith("FID_") else f"FID_{app_ref}"
                for rank, pid, pname in matched_owners:
                    _add_entry(app_owners, app_ref, rank, pid, pname)
                    if rank <= 2 and pid not in pid_fid:
                        pid_fid[pid] = fid_norm

        for r in self.asset_appearance_table().rows:
            owners = app_owners.get(r.key.removeprefix("FID_"), []) or app_owners.get(r.key, [])
            if not owners:
                continue
            v = str(r.values.get("ボイス", ""))
            f = str(r.values.get("フェイス", "")).partition("_")[0]
            if v:
                for rank, pid, pname in owners:
                    _add_entry(raw_buckets["voice"], v, rank, pid, pname)
            if f:
                for rank, pid, pname in owners:
                    _add_entry(raw_buckets["face"], f, rank, pid, pname)

        out: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
        for bucket, mp_dict in raw_buckets.items():
            b_out: dict[str, list[tuple[str, str, str]]] = {}
            for code, lst in mp_dict.items():
                lst.sort(key=lambda x: (x[0], x[1]))
                top = lst[:3]
                b_out[code] = [
                    (pid, pname, pid_fid.get(pid, f"FID_{pid.removeprefix('PID_')}"))
                    for _rank, pid, pname in top
                ]
            out[bucket] = b_out
        return out

    def model_owner_hints(self) -> dict[str, dict[str, str]]:
        """Map body/head/hair/voice/face IDs to representative character Chinese names."""
        by_pids = self.model_owner_pids()
        out: dict[str, dict[str, str]] = {}
        for bucket, mp_dict in by_pids.items():
            b_out: dict[str, str] = {}
            for code, entries in mp_dict.items():
                names: list[str] = []
                for _pid, pname, _fid in entries:
                    if pname not in names:
                        names.append(pname)
                if names:
                    b_out[code] = "/".join(names)
            out[bucket] = b_out
        return out

    def _asset_tokens_for_person(self, pid: str) -> set[str]:
        tokens: set[str] = set()
        seen: set[str] = set()
        cur = pid
        while cur and cur not in seen:
            seen.add(cur)
            tokens.add(cur)
            row = self.find_person_row(cur)
            if row is None:
                break
            raw_flags = str(row.values.get("アセットフラグ", ""))
            for part in raw_flags.split(","):
                p = part.strip()
                if p:
                    tokens.add(p)
            cur = str(row.values.get("アセット流用", ""))
        return tokens

    def find_asset_rules_for_person(self, pid: str) -> list[gb.Row]:
        tokens = self._asset_tokens_for_person(pid)
        out: list[gb.Row] = []
        for r in self.asset_rules_table().rows:
            conds = r.values.get("条件") or []
            row_tokens = {tok for clause in conds for tok in clause}
            if row_tokens & tokens:
                out.append(r)
        return out

    def _direct_asset_tokens_for_person(self, pid: str) -> set[str]:
        """Return tokens directly declared on `pid` (its PID and `アセットフラグ`, excluding `アセット流用`)."""
        tokens: set[str] = {pid} if pid else set()
        row = self.find_person_row(pid)
        if row is not None:
            raw_flags = str(row.values.get("アセットフラグ", ""))
            for part in raw_flags.split(","):
                p = part.strip()
                if p:
                    tokens.add(p)
        return tokens

    def _token_to_person_pids(self) -> dict[str, set[str]]:
        """Cached reverse index: effective asset token -> set of all Person.bin PIDs using it."""
        cache_key = (id(self.cur_bins["person"]), self._edit_seq)
        cached = getattr(self, "_tok_users_cache", None)
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        person_by_pid = {r.key: r for r in self.person_table().rows if r.key}
        tok_users: dict[str, set[str]] = {}
        for pid in person_by_pid:
            seen_p: set[str] = set()
            cur = pid
            while cur and cur not in seen_p:
                seen_p.add(cur)
                tok_users.setdefault(cur, set()).add(pid)
                prow = person_by_pid.get(cur)
                if prow is None:
                    break
                raw_flags = str(prow.values.get("アセットフラグ", ""))
                if raw_flags:
                    for part in raw_flags.split(","):
                        p = part.strip()
                        if p:
                            tok_users.setdefault(p, set()).add(pid)
                cur = str(prow.values.get("アセット流用", ""))
        self._tok_users_cache = (cache_key, tok_users)
        return tok_users

    def _is_canonical_token_owner(self, pid: str, tok: str) -> bool:
        """Return True when `pid` is the sole user or canonical base owner of `tok`."""
        tok_users = self._token_to_person_pids()
        users = tok_users.get(tok, set())
        if not users or users == {pid}:
            return True
        prow = self.find_person_row(pid)
        if prow is None or str(prow.values.get("アセット流用", "")).strip():
            return False
        suffix = pid.removeprefix("PID_")
        if tok == pid:
            # Base PID is canonical owner if all other users only inherit it via アセット流用
            return True
        if tok == f"AID_{suffix}" and tok in self._direct_asset_tokens_for_person(pid):
            # Canonical base owner (e.g. PID_カイ owns AID_カイ; PID_冥将_カイ does not)
            return True
        return False

    def _rule_sharing_mode(self, rule: gb.Row, pid: str) -> str:
        """Classify how `rule` is shared relative to `pid`:
        - `'exclusive'`: safe to edit in-place for `pid`
        - `'multi_clause'`: rule also contains clauses for other characters
        - `'inherited'`: rule matches `pid` only through `アセット流用` inherited tokens
        - `'shared_aid'`: rule matches a shared `AID_*` token that `pid` does not canonically own
        """
        tokens = self._asset_tokens_for_person(pid)
        direct_tokens = self._direct_asset_tokens_for_person(pid)
        conds = rule.values.get("条件") or []
        if not conds:
            return "shared_aid"
        if not all(any(tok in tokens for tok in cl) for cl in conds):
            return "multi_clause"
        if not any(any(tok in direct_tokens for tok in cl) for cl in conds):
            return "inherited"
        # Check whether every clause is anchored by a direct token owned canonically by `pid`
        for cl in conds:
            direct_hits = [tok for tok in cl if tok in direct_tokens]
            if not direct_hits:
                return "inherited"
            if not any(self._is_canonical_token_owner(pid, tok) for tok in direct_hits):
                return "shared_aid"
        return "exclusive"

    def _is_appearance_shared(self, app_ref: str, pid: str, *, own_rule: gb.Row | None = None) -> bool:
        """Return True when `app_ref` (`容姿` / `FID_*`) is referenced by any conditional rule not exclusive to `pid`."""
        if not app_ref:
            return False
        bare = app_ref.removeprefix("FID_")
        fid = f"FID_{bare}"
        targets = {bare, fid}
        for r in self.asset_rules_table().rows:
            ref = str(r.values.get("容姿", "")).strip()
            if ref not in targets:
                continue
            conds = r.values.get("条件") or []
            if not conds:
                continue
            if r is own_rule:
                if self._rule_sharing_mode(r, pid) != "exclusive":
                    return True
                continue
            if self._rule_sharing_mode(r, pid) != "exclusive":
                return True
        return False

    def _next_unique_appearance_ref(self, base_suffix: str) -> str:
        """Allocate a fresh `容姿` reference name whose `FID_<name>` does not collide with existing rows."""
        existing = {r.key for r in self.asset_appearance_table().rows if r.key}
        cand = base_suffix
        n = 2
        while f"FID_{cand}" in existing or cand in existing:
            cand = f"{base_suffix}_{n}"
            n += 1
        return cand

    def _rule_matching_person_pids(self, rule: gb.Row) -> set[str]:
        """Return all Person.bin PIDs whose effective asset tokens match at least one clause in `rule`."""
        tok_users = self._token_to_person_pids()
        matched: set[str] = set()
        for cl in (rule.values.get("条件") or []):
            # All person-identifying tokens in this clause must be present on a character for the clause to match it
            clause_pid_sets = [tok_users[tok] for tok in cl if tok in tok_users]
            if not clause_pid_sets:
                continue
            common = set(clause_pid_sets[0])
            for s in clause_pid_sets[1:]:
                common &= s
            matched |= common
        return matched

    @staticmethod
    def _is_rule_exclusive_to_tokens(rule: gb.Row, tokens: set[str]) -> bool:
        """Return True iff every condition clause in `rule` references at least one token of this character."""
        conds = rule.values.get("条件") or []
        return bool(conds) and all(any(tok in tokens for tok in cl) for cl in conds)

    @staticmethod
    def _pick_primary_asset_rule(
        tokens: set[str],
        idx_rules: list[tuple[int, gb.Row]],
        direct_tokens: set[str] | None = None,
        pid: str = "",
    ) -> gb.Row | None:
        return msb.pick_primary_asset_rule(tokens, idx_rules, direct_tokens=direct_tokens, pid=pid)

    def find_primary_asset_rule(self, pid: str) -> gb.Row | None:
        rules = self.find_asset_rules_for_person(pid)
        if not rules:
            return None
        tokens = self._asset_tokens_for_person(pid)
        direct_tokens = self._direct_asset_tokens_for_person(pid)
        return self._pick_primary_asset_rule(tokens, list(enumerate(rules)), direct_tokens=direct_tokens, pid=pid)

    def person_fid_map(self) -> dict[str, str]:
        """Build a fast token-indexed `PID -> real FID_*` mapping across all Person.bin rows."""
        cache_key = (id(self.cur_bins["person"]), id(self.cur_bins["asset"]), self._edit_seq)
        cached = getattr(self, "_fid_map_cache", None)
        if cached is not None and cached[0] == cache_key:
            return cached[1]

        fid_map = self.resolve_fids(self.person_table().rows, self.asset_rules_table().rows,
                                    self.asset_appearance_table().rows)
        self._fid_map_cache = (cache_key, fid_map)
        return fid_map

    @classmethod
    def resolve_fids(cls, persons, rules, appearances) -> dict[str, str]:
        """Resolve effective appearance bindings without creating a session."""
        return msb.resolve_person_fids(persons, rules, appearances)

    def find_default_body_rule(
        self,
        pid: str,
        *,
        primary_rule: gb.Row | None = None,
        exclude_rule: gb.Row | None = None,
    ) -> gb.Row | None:
        """Find the default-outfit body rule (e.g. `['AID_カイ', 'デフォルト衣装']`) by condition structure.

        Locates canonical default-outfit body slots even when `体モデル` has been cleared to `""`,
        so clearing and re-filling always target the same rule and multi-variant characters (e.g.
        `PID_イシュマール` 男/女 身体A..E) stay locked to their deterministic primary variant.
        """
        rules = self.find_asset_rules_for_person(pid)
        if not rules:
            return None
        tokens = self._asset_tokens_for_person(pid)
        allowed_extra = {"デフォルト衣装", "JID_無職", "デモ", "拠点"}
        variant_extra = {"男", "女", "身体A", "身体B", "身体C", "身体D", "身体E"}
        avoid_tokens = {"3部", "SID_冥界兵", "AID_方尖塔", "ダンジョン", "!デフォルト衣装"}

        # Match primary_rule gender token (e.g. 男/女 for PID_イシュマール) when present
        pref_gender = ""
        pr = primary_rule if primary_rule is not None else self.find_primary_asset_rule(pid)
        if pr is not None:
            for cl in (pr.values.get("条件") or []):
                if any(tok in tokens for tok in cl):
                    if "男" in cl:
                        pref_gender = "男"
                        break
                    if "女" in cl:
                        pref_gender = "女"
                        break

        cands: list[tuple[int, int, int, int, int, gb.Row]] = []
        for idx, r in enumerate(rules):
            if exclude_rule is not None and r is exclude_rule:
                continue
            has_body = bool(r.values.get("体モデル"))
            is_non_body_slot = bool(
                r.values.get("頭モデル")
                or r.values.get("髪モデル")
                or r.values.get("容姿")
                or r.values.get("アニメ")
            )
            conds = r.values.get("条件") or []
            mode = self._rule_sharing_mode(r, pid)
            has_own_pid = bool(pid) and all(pid in cl for cl in conds) and bool(conds)
            # Own PID override rule (created for inheriting/shared-AID variants) beats inherited rules
            if has_own_pid and mode == "exclusive":
                owner_pen = 0
            elif mode == "exclusive":
                owner_pen = 1
            elif mode == "multi_clause":
                owner_pen = 2
            else:
                owner_pen = 3

            for cl in conds:
                if not any(tok in tokens for tok in cl):
                    continue
                if any(t in avoid_tokens or (t.startswith("JID_") and t != "JID_無職") for t in cl):
                    continue
                extras = [t for t in cl if t not in tokens]
                gender_pen = 0
                if pref_gender and (("男" in extras) or ("女" in extras)):
                    gender_pen = 0 if pref_gender in extras else 1

                # True default-outfit body slot: eligible even when 体モデル is empty ("")
                if not is_non_body_slot and extras == ["デフォルト衣装"]:
                    cands.append((owner_pen, 0, gender_pen, len(cl), idx, r))
                elif (
                    not is_non_body_slot
                    and "デフォルト衣装" in extras
                    and all(t in ({"デフォルト衣装"} | variant_extra) for t in extras)
                ):
                    cands.append((owner_pen, 1, gender_pen, len(cl), idx, r))
                elif has_body:
                    if not extras:
                        cands.append((owner_pen, 2, gender_pen, len(cl), idx, r))
                    elif "デフォルト衣装" in extras and all(t in (allowed_extra | variant_extra) for t in extras):
                        cands.append((owner_pen, 3, gender_pen, len(cl), idx, r))
                    elif all(t in allowed_extra for t in extras):
                        cands.append((owner_pen, 4, gender_pen, len(cl), idx, r))
                    elif "デフォルト衣装" in extras:
                        cands.append((owner_pen, 5, gender_pen, len(cl), idx, r))
        if not cands:
            return None
        cands.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        return cands[0][5]

    def find_appearance_row(self, fid_or_name: str) -> gb.Row | None:
        if not fid_or_name:
            return None
        cands = (fid_or_name, f"FID_{fid_or_name}") if not fid_or_name.startswith("FID_") else (fid_or_name,)
        for r in self.asset_appearance_table().rows:
            if r.key in cands:
                return r
        return None

    def linked_asset_summary(self, pid: str) -> dict[str, Any]:
        rule = self.find_primary_asset_rule(pid)
        default_body = self.find_default_body_rule(pid, primary_rule=rule)
        if rule is not None and rule.values.get("体モデル"):
            body_rule = rule
        else:
            body_rule = default_body
        app_ref = str(rule.values.get("容姿", "")) if rule is not None else ""
        app_row = self.find_appearance_row(app_ref)
        fid_key = app_row.key if app_row is not None else (
            app_ref if app_ref.startswith("FID_") else (f"FID_{app_ref}" if app_ref else f"FID_{pid.removeprefix('PID_')}")
        )
        fallback_fid = self.resolve_face_arc_fallback_fid(pid, fid_key)
        face_id = str(app_row.values.get("フェイス", "")).strip() if app_row is not None else ""
        voice = str(app_row.values.get("ボイス", "")) if app_row is not None else ""
        face_prefix = face_id.partition("_")[0] if face_id else ""
        spine_dir = (
            self.staged_portraits.get(face_id)
            or (self.staged_portraits.get(face_prefix) if face_prefix else None)
            or self.existing_mod_portraits.get(face_id)
            or (self.existing_mod_portraits.get(face_prefix) if face_prefix else None)
        )
        spine_staged = (face_id in self.staged_portraits) or (bool(face_prefix) and face_prefix in self.staged_portraits)

        def _fval(r: gb.Row | None, k: str, default: float) -> float:
            if r is None:
                return default
            v = r.values.get(k)
            return float(v) if v is not None else default

        return {
            "rule": rule,
            "body_rule": body_rule,
            "appearance_ref": app_ref,
            "appearance_row": app_row,
            "fid_key": fid_key,
            "fallback_fid": fallback_fid,
            "face_id": face_id,
            "voice": voice,
            "body_model": str(body_rule.values.get("体モデル", "")) if body_rule else "",
            "head_model": str(rule.values.get("頭モデル", "")) if rule else "",
            "hair_model": str(rule.values.get("髪モデル", "")) if rule else "",
            "anime": list(rule.values.get("アニメ", [])) if rule else [],
            "face_anime": str(rule.values.get("表情アニメ", "")) if rule else "",
            "body_scale": _fval(rule, "全身", 1.0),
            "head_scale": _fval(rule, "頭", 1.0),
            "skin_color": int(rule.values.get("肌カラー", 0)) if rule else 0,
            "hair_color": int(rule.values.get("髪カラー", 0)) if rule else 0,
            "eye_color": int(rule.values.get("目基本色", 0)) if rule else 0,
            "mask0": int(rule.values.get("マスク０", 0)) if rule else 0,
            "mask1": int(rule.values.get("マスク１", 0)) if rule else 0,
            "mask2": int(rule.values.get("マスク２", 0)) if rule else 0,
            "eye_level": (_fval(app_row, "EyeLevelX", -1.0), _fval(app_row, "EyeLevelY", -1.0)),
            "eye_center": (_fval(app_row, "EyeCenterX", -1.0), _fval(app_row, "EyeCenterY", -1.0)),
            "face_center": (_fval(app_row, "FaceCenterX", -1.0), _fval(app_row, "FaceCenterY", -1.0)),
            "spine_dir": str(spine_dir) if spine_dir else "",
            "spine_staged": spine_staged,
        }

    def available_model_catalog(self) -> dict[str, list[str]]:
        bodies, heads, hairs, voices, faces = set(), set(), set(), set(), set()
        for r in self.asset_rules_table().rows:
            if r.values.get("体モデル"):
                bodies.add(str(r.values["体モデル"]))
            if r.values.get("頭モデル"):
                heads.add(str(r.values["頭モデル"]))
            if r.values.get("髪モデル"):
                hairs.add(str(r.values["髪モデル"]))
        for r in self.asset_appearance_table().rows:
            if r.values.get("ボイス"):
                voices.add(str(r.values["ボイス"]))
            if r.values.get("フェイス"):
                faces.add(str(r.values["フェイス"]).partition("_")[0])
        return {
            "bodies": sorted(bodies),
            "heads": sorted(heads),
            "hairs": sorted(hairs),
            "voices": sorted(voices),
            "faces": sorted(faces),
        }

    def _next_asset_rule_key(self, suffix: str) -> str:
        rtbl = self.asset_rules_table()
        used = {r.key for r in rtbl.rows if r.key}
        base = f"G0Asset_{suffix}"
        if base not in used:
            return base
        n = 2
        while f"{base}_{n}" in used:
            n += 1
        return f"{base}_{n}"

    def update_asset_appearance(
        self,
        pid: str,
        rule_updates: dict[str, Any] | None = None,
        appearance_updates: dict[str, Any] | None = None,
    ) -> None:
        """Update or materialize the character's AssetTable rule & 容姿情報 row."""
        prow = self.find_person_row(pid)
        if prow is None:
            raise KeyError(f"未找到角色: {pid}")
        rule_updates = rule_updates or {}
        appearance_updates = appearance_updates or {}
        suffix = pid.removeprefix("PID_")
        rtbl = self.asset_rules_table()
        atbl = self.asset_appearance_table()
        rfmap = {f.unique_name: f for f in rtbl.fields}
        afmap = {f.unique_name: f for f in atbl.fields}

        # Validate & coerce all rule/appearance inputs before materializing rows
        coerced_rule: dict[str, Any] = {}
        for k, v in rule_updates.items():
            fdef = rfmap.get(k)
            if fdef is not None:
                coerced_rule[k] = parse_rgba_hex(v) if fdef.ftype == "color" else ic.coerce_field_value(fdef.ftype, v)
        coerced_app: dict[str, Any] = {}
        for k, v in appearance_updates.items():
            fdef = afmap.get(k)
            if fdef is not None:
                coerced_app[k] = ic.coerce_field_value(fdef.ftype, v)

        if not coerced_rule and not coerced_app:
            return

        tokens = self._asset_tokens_for_person(pid)
        direct_tokens = self._direct_asset_tokens_for_person(pid)
        tok_users = self._token_to_person_pids()
        rule = self.find_primary_asset_rule(pid)
        default_body_rule = self.find_default_body_rule(pid, primary_rule=rule)
        body_rule = rule if (rule is not None and rule.values.get("体モデル")) else default_body_rule
        asset_changed = False

        def _isolate_rule_for_person(src_rule: gb.Row, _sharing_mode: str = "") -> gb.Row:
            """Create a strictly `pid`-exclusive rule from `src_rule` using per-clause sharing analysis.

            For each clause `cl` of `src_rule`:
            - Clauses not matching `pid` remain untouched on `src_rule`.
            - Clauses anchored by a sole-user direct token (only `pid` uses it) are migrated to
              the new rule and removed from `src_rule` (when other clauses remain).
            - Clauses matching `pid` through a shared/inherited token stay untouched on `src_rule`
              and are copied into the new rule with matching tokens rewritten to `pid`.
            """
            orig_conds = list(src_rule.values.get("条件") or [])
            new_conds: list[list[str]] = []
            keep_on_src: list[list[str]] = []
            seen_new: set[tuple[str, ...]] = set()

            for cl in orig_conds:
                if not any(tok in tokens for tok in cl):
                    keep_on_src.append(cl)
                    continue
                is_sole_clause = any(
                    tok in direct_tokens and tok_users.get(tok, set()) <= {pid}
                    for tok in cl
                )
                if is_sole_clause:
                    c_copy = list(cl)
                    t_cl = tuple(c_copy)
                    if t_cl not in seen_new:
                        seen_new.add(t_cl)
                        new_conds.append(c_copy)
                else:
                    # Keep shared/inherited clause intact on src_rule and rewrite for `pid` on new_r
                    keep_on_src.append(cl)
                    rewritten: list[str] = []
                    for tok in cl:
                        if tok in tokens:
                            if pid not in rewritten:
                                rewritten.append(pid)
                        else:
                            rewritten.append(tok)
                    t_cl = tuple(rewritten)
                    if rewritten and t_cl not in seen_new:
                        seen_new.add(t_cl)
                        new_conds.append(rewritten)

            if not new_conds:
                new_conds = [[pid]]
            if keep_on_src and keep_on_src != orig_conds:
                src_rule.values["条件"] = keep_on_src

            new_r = copy.deepcopy(src_rule)
            new_r.key = self._next_asset_rule_key(suffix)
            new_r.idx = len(rtbl.rows)
            new_r.excel_row = max((r.excel_row for r in rtbl.rows), default=0) + 1
            new_r.in_sheet_tbl = True
            new_r.values["条件"] = new_conds
            rtbl.rows.append(new_r)
            return new_r

        # Handle `体モデル` independently so reads (`body_rule`) and writes stay consistent
        has_body_update = "体モデル" in coerced_rule
        new_body_val = coerced_rule.pop("体モデル", None) if has_body_update else None

        if has_body_update:
            if body_rule is not None and body_rule is not rule:
                b_mode = self._rule_sharing_mode(body_rule, pid)
                if b_mode == "exclusive":
                    if body_rule.values.get("体モデル") != new_body_val:
                        body_rule.values["体モデル"] = new_body_val
                        asset_changed = True
                else:
                    excl_body = _isolate_rule_for_person(body_rule, b_mode)
                    excl_body.values["体モデル"] = new_body_val
                    asset_changed = True
                if new_body_val == "" and rule is not None and rule.values.get("体モデル"):
                    if self._rule_sharing_mode(rule, pid) == "exclusive":
                        rule.values["体モデル"] = ""
                        asset_changed = True
            else:
                # Primary rule holds (or will hold) `体モデル`
                coerced_rule["体モデル"] = new_body_val
                if new_body_val == "":
                    under_body = self.find_default_body_rule(pid, primary_rule=rule, exclude_rule=rule)
                    if under_body is not None and under_body.values.get("体モデル"):
                        db_mode = self._rule_sharing_mode(under_body, pid)
                        if db_mode == "exclusive":
                            under_body.values["体モデル"] = ""
                        else:
                            excl_db = _isolate_rule_for_person(under_body, db_mode)
                            excl_db.values["体モデル"] = ""
                        asset_changed = True

        if coerced_rule or coerced_app:
            cur_app_ref = str(rule.values.get("容姿", "")).strip() if rule is not None else ""
            cur_app_row = self.find_appearance_row(cur_app_ref) if cur_app_ref else None
            needs_rule_write = rule is None or any(rule.values.get(k) != v for k, v in coerced_rule.items())
            needs_app_write = bool(coerced_app) and (
                cur_app_row is None or any(cur_app_row.values.get(k) != v for k, v in coerced_app.items())
            )
            if rule is None and (needs_rule_write or needs_app_write):
                aid = f"AID_{suffix}"
                if not str(prow.values.get("アセットフラグ", "")):
                    prow.values["アセットフラグ"] = aid
                    self.dirty_bins["person"] = True
                rule = copy.deepcopy(rtbl.rows[0])
                rule.key = self._next_asset_rule_key(suffix)
                rule.idx = len(rtbl.rows)
                rule.excel_row = max((r.excel_row for r in rtbl.rows), default=0) + 1
                rule.in_sheet_tbl = True
                rule.values["条件"] = [[aid]]
                rule.values["容姿"] = suffix
                rtbl.rows.append(rule)
                asset_changed = True
            elif rule is not None and (needs_rule_write or needs_app_write):
                # Isolate shared/inherited primary rule even when ONLY `coerced_app` (portrait/voice) is updated
                r_mode = self._rule_sharing_mode(rule, pid)
                if r_mode != "exclusive":
                    rule = _isolate_rule_for_person(rule, r_mode)
                    asset_changed = True

            if rule is not None:
                for k, coerced in coerced_rule.items():
                    if rule.values.get(k) != coerced:
                        rule.values[k] = coerced
                        asset_changed = True

        if coerced_app:
            assert rule is not None
            app_ref = str(rule.values.get("容姿", "")).strip()
            src_app_row = self.find_appearance_row(app_ref) if app_ref else None
            # Only mutate/fork FID if at least one appearance field actually changes
            needs_app_write = src_app_row is None or any(
                src_app_row.values.get(k) != coerced for k, coerced in coerced_app.items()
            )
            if needs_app_write:
                if not app_ref or self._is_appearance_shared(app_ref, pid, own_rule=rule):
                    new_app_ref = self._next_unique_appearance_ref(suffix)
                    base_app = src_app_row if src_app_row is not None else atbl.rows[0]
                    app_row = copy.deepcopy(base_app)
                    app_row.key = f"FID_{new_app_ref}"
                    app_row.idx = len(atbl.rows)
                    app_row.excel_row = max((r.excel_row for r in atbl.rows), default=0) + 1
                    atbl.rows.append(app_row)
                    rule.values["容姿"] = new_app_ref
                    if src_app_row is not None and src_app_row.key != app_row.key:
                        orig_src = self.forked_fid_sources.get(src_app_row.key, src_app_row.key)
                        if orig_src and orig_src != app_row.key:
                            self.forked_fid_sources[app_row.key] = orig_src
                    asset_changed = True
                else:
                    app_row = src_app_row
                    if app_row is None:
                        fid = app_ref if app_ref.startswith("FID_") else f"FID_{app_ref}"
                        app_row = copy.deepcopy(atbl.rows[0])
                        app_row.key = fid
                        app_row.idx = len(atbl.rows)
                        app_row.excel_row = max((r.excel_row for r in atbl.rows), default=0) + 1
                        atbl.rows.append(app_row)
                        asset_changed = True
                for k, coerced in coerced_app.items():
                    if app_row.values.get(k) != coerced:
                        app_row.values[k] = coerced
                        asset_changed = True

        if asset_changed:
            self.dirty_bins["asset"] = True
            self._edit_seq += 1
