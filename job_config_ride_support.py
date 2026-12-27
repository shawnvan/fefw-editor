"""job_config_ride_support.py - Mixin for 乗り物 (ride) and 支援効果 (support group) operations."""
from __future__ import annotations

import copy
from typing import Any

import gamedata_bin as gb
import mod_session_base as msb
from job_config_models import (
    RIDE_KIND_LABELS,
    RIDE_STAT_TIERS,
    SCALAR_TYPE_BOUNDS,
    STAT_FIELDS,
    SUPPORT_EMPTY_GROUP,
    SUPPORT_STAGE_LABELS,
    SUPPORT_STAT_FIELDS,
    _UNSET,
    _effective_int_bounds,
    _norm_val,
)


class JobRideSupportMixin:
    """Ride (乗り物) and support-effect group (支援効果) query, edit, clone, undo, and restore methods."""

    def ride_name(self, rid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        if not rid:
            return ""
        rrow = self.find_ride_row(rid)
        mkey = str(rrow.values.get("名前", "") or "") if rrow is not None else ""
        return msb.resolve_ride_name(
            rid,
            mkey,
            mod_ride_msgs=self._mod_ride_msgs,
            van_ride_msgs=self._van_ride_msgs,
            ride_details_by_key=self._ride_details_by_key,
        )

    def ride_info(self, rid: str) -> dict[str, Any] | None:
        if not rid:
            return None
        rrow = self.find_ride_row(rid)
        rd = self._ride_details_by_key.get(rid, {})
        name = self.ride_name(rid)
        hkey = str(rrow.values.get("ヘルプ", "") or "") if rrow is not None else ""
        help_txt = ""
        if hkey:
            help_txt = self._mod_ride_msgs.get(hkey, "") or self._van_ride_msgs.get(hkey, "")
        if not help_txt:
            help_txt = str(rd.get("description", "") or "")
        if not help_txt and hkey:
            cur_msgs = self._cur_msg_texts()
            help_txt = cur_msgs.get(hkey, "") or self._van_msg_texts.get(hkey, "")
        kind_str = ""
        if rrow is not None:
            kv_raw = rrow.values.get("種類")
            if isinstance(kv_raw, int) and not isinstance(kv_raw, bool):
                kind_str = RIDE_KIND_LABELS.get(kv_raw, f"未知({kv_raw})")
            elif kv_raw is not None and str(kv_raw):
                kind_str = str(kv_raw)
        if not kind_str:
            kind_str = str(rd.get("type", "") or "")
        users = [
            r.key for r in self.jobs_table().rows
            if str(r.values.get("乗り物", "") or "") == rid
        ]
        skills_lv1 = list(rrow.values.get("騎乗スキル1段階", []) or []) if rrow else []
        skills_lv2 = list(rrow.values.get("騎乗スキル2段階", []) or []) if rrow else []
        return {
            "rid": rid,
            "name": name,
            "type": kind_str,
            "description": help_txt,
            "innate": int(rrow.values.get("固有", 0)) if rrow else 0,
            "growth": int(rrow.values.get("成長", 0)) if rrow else 0,
            "skills_lv1": skills_lv1,
            "skills_lv2": skills_lv2,
            "catalog_skills": rd.get("skills", []),
            "users": users,
        }

    def all_ride_ids(self) -> list[str]:
        rt = self.ride_table()
        if rt is None:
            return []
        return [r.key for r in rt.rows if r.key]

    def find_ride_row(self, rid: str, bf: gb.BinFile | None = None) -> gb.Row | None:
        if not rid:
            return None
        tbl = (bf or self.cur_job).table("乗り物")
        if tbl is None:
            return None
        return next((r for r in tbl.rows if r.key == rid), None)

    def ride_is_editable(self, rid: str) -> bool:
        return bool(rid and rid != "RID_無し" and self.find_ride_row(rid) is not None)

    def jobs_using_ride(self, rid: str) -> list[str]:
        if not rid:
            return []
        return [
            r.key for r in self.jobs_table().rows
            if r.key and str(r.values.get("乗り物", "") or "") == rid
        ]

    def ride_status(self, rid: str) -> str:
        cur = self.find_ride_row(rid, self.cur_job)
        if cur is None:
            return "missing"
        base = self.find_ride_row(rid, self.base_job)
        van = self.find_ride_row(rid, self.van_job)
        if base is not None and self._row_changed_fields(base, cur):
            return "session_modified"
        if van is not None and self._row_changed_fields(van, cur):
            return "mod_modified"
        return "vanilla"

    def ride_tier_stats(self, rid: str, tier: int) -> dict[str, int]:
        if not (1 <= tier <= RIDE_STAT_TIERS):
            raise ValueError(f"坐骑成长阶段应为 1~{RIDE_STAT_TIERS}，收到: {tier}")
        row = self.find_ride_row(rid)
        if row is None:
            raise KeyError(f"坐骑不存在: {rid!r}")
        suf = "" if tier == 1 else f"#{tier}"
        return {jp: int(row.values.get(f"{jp}{suf}", 0) or 0) for jp, _ in STAT_FIELDS}

    def _coerce_ride_field(self, fdef: gb.FieldDef, raw: Any, *, existing_val: Any = _UNSET) -> Any:
        ft = fdef.ftype
        if ft in SCALAR_TYPE_BOUNDS:
            type_lo, type_hi = SCALAR_TYPE_BOUNDS[ft]
            if isinstance(raw, bool):
                raise ValueError(f"字段 {fdef.unique_name} 不接受布尔值")
            try:
                iv = int(str(raw).strip(), 0) if isinstance(raw, str) else int(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"字段 {fdef.unique_name} 需要整数，收到: {raw!r}") from exc
            if iv < type_lo or iv > type_hi:
                raise ValueError(f"字段 {fdef.unique_name} 超出 {ft} 范围 [{type_lo}, {type_hi}]: {iv}")
            elo, ehi = _effective_int_bounds(fdef)
            if (iv < elo or iv > ehi) and (existing_val is _UNSET or iv != existing_val):
                raise ValueError(f"字段 {fdef.unique_name} 超出表内声明范围 [{elo}, {ehi}]: {iv}")
            return iv
        if ft in ("data[]", "string[]"):
            if not isinstance(raw, (list, tuple)):
                raise ValueError(f"字段 {fdef.unique_name} 需要字符串列表，收到: {type(raw).__name__}")
            return [str(x).strip() for x in raw if str(x).strip()]
        if ft in ("string", "data"):
            if not isinstance(raw, str):
                raise ValueError(f"字段 {fdef.unique_name} 需要字符串，收到: {type(raw).__name__}")
            return raw.strip()
        raise ValueError(f"坐骑表暂不支持直接编辑字段类型 {ft} ({fdef.unique_name})")

    def update_ride_fields(self, rid: str, updates: dict[str, Any]) -> list[str]:
        """Atomically validate and update existing `Job.bin :: 乗り物` row fields (no row expansion)."""
        if not rid or rid == "RID_無し":
            raise ValueError("占位坐骑 RID_無し 不可编辑")
        rt = self.ride_table()
        row = self.find_ride_row(rid)
        if rt is None or row is None:
            raise KeyError(f"坐骑不存在: {rid!r}")
        fdef_map = {f.unique_name: f for f in rt.fields}
        coerced: dict[str, Any] = {}
        for k, raw in updates.items():
            if k in ("RID", "名前", "ヘルプ"):
                raise ValueError(f"暂不支持直接修改坐骑键/文本键字段: {k}")
            fdef = fdef_map.get(k)
            if fdef is None:
                raise KeyError(f"乗り物 表不存在字段: {k!r}")
            coerced[k] = self._coerce_ride_field(fdef, raw, existing_val=row.values.get(k))
        changed: list[str] = []
        for k, val in coerced.items():
            if _norm_val(row.values.get(k)) != _norm_val(val):
                row.values[k] = copy.deepcopy(val)
                changed.append(k)
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def apply_ride_all_tiers_delta(
        self,
        rid: str,
        delta: int,
        *,
        include_extra: bool = False,
    ) -> list[str]:
        """Adjust Lv1~Lv10 ride stat bonuses by `delta` clamped to per-field table bounds."""
        if not self.ride_is_editable(rid):
            raise ValueError(f"坐骑 {rid!r} 不可编辑")
        rt = self.ride_table()
        row = self.find_ride_row(rid)
        assert rt is not None and row is not None
        fdef_map = {f.unique_name: f for f in rt.fields}
        stat_cols = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        updates: dict[str, int] = {}
        for tier in range(1, RIDE_STAT_TIERS + 1):
            suf = "" if tier == 1 else f"#{tier}"
            for jp, _ in stat_cols:
                k = f"{jp}{suf}"
                lo, hi = _effective_int_bounds(fdef_map[k])
                cur_v = int(row.values.get(k, 0) or 0)
                updates[k] = max(lo, min(hi, cur_v + int(delta)))
        return self.update_ride_fields(rid, updates)

    def undo_ride(self, rid: str) -> bool:
        cur = self.find_ride_row(rid, self.cur_job)
        base = self.find_ride_row(rid, self.base_job)
        if cur is None or base is None:
            return False
        if not self._row_changed_fields(base, cur):
            return False
        cur.values = copy.deepcopy(base.values)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def restore_ride_vanilla(self, rid: str) -> bool:
        cur = self.find_ride_row(rid, self.cur_job)
        van = self.find_ride_row(rid, self.van_job)
        if cur is None or van is None:
            return False
        if not self._row_changed_fields(van, cur):
            return False
        cur.values = copy.deepcopy(van.values)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    @staticmethod
    def _find_support_group(bf: gb.BinFile | None, group_name: str) -> gb.Group | None:
        if bf is None or not group_name:
            return None
        st = bf.table("支援効果")
        if st is None:
            return None
        return next((g for g in st.groups if g.name == group_name), None)

    @staticmethod
    def _support_rows_sig(grp: gb.Group | None) -> list[tuple[tuple[str, int], ...]] | None:
        if grp is None:
            return None
        return [
            tuple((k, int(r.values.get(k, 0))) for k, _ in SUPPORT_STAT_FIELDS)
            for r in grp.rows
        ]

    def support_group_names(self) -> list[str]:
        st = self.support_table()
        if st is None:
            return []
        return [g.name for g in st.groups if g.name]

    def support_group_summary(self, group_name: str) -> list[dict[str, int]]:
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            return []
        return [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in grp.rows]

    def vanilla_support_group_summary(self, group_name: str) -> list[dict[str, int]]:
        grp = self._find_support_group(self.van_job, group_name)
        if grp is None:
            return []
        return [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in grp.rows]

    def support_group_is_vanilla(self, group_name: str) -> bool:
        return self._find_support_group(self.van_job, group_name) is not None

    def support_group_is_editable(self, group_name: str) -> bool:
        grp = self._find_support_group(self.cur_job, group_name)
        return grp is not None and len(grp.rows) == len(SUPPORT_STAGE_LABELS) and group_name != SUPPORT_EMPTY_GROUP

    @staticmethod
    def _reindex_support_groups(st: gb.Table) -> None:
        for gi, g in enumerate(st.groups):
            g.idx = gi
            for ri, r in enumerate(g.rows):
                r.idx = ri

    def support_group_origin(self, group_name: str) -> str:
        cur_g = self._find_support_group(self.cur_job, group_name)
        if cur_g is None:
            return "missing"
        base_g = self._find_support_group(self.base_job, group_name)
        van_g = self._find_support_group(self.van_job, group_name)
        cur_sig = self._support_rows_sig(cur_g)
        if base_g is None:
            return "session_added"
        if cur_sig != self._support_rows_sig(base_g):
            return "session_edited"
        if van_g is None:
            return "mod_added"
        if cur_sig != self._support_rows_sig(van_g):
            return "mod_modified"
        return "vanilla"

    def support_group_max_preview(self, group_name: str) -> str:
        rows = self.support_group_summary(group_name)
        if not rows:
            return "无加成"
        top = rows[-1]
        nonzero = [f"{zh}{v:+d}" for k, zh in SUPPORT_STAT_FIELDS if (v := int(top.get(k, 0))) != 0]
        return "、".join(nonzero) if nonzero else "全 0"

    def all_support_group_statuses(self) -> list[dict[str, Any]]:
        st = self.support_table()
        if st is None:
            return []
        users_by_grp: dict[str, list[str]] = {}
        for r in self.jobs_table().rows:
            if not r.key:
                continue
            g = str(r.values.get("支援効果", "") or "")
            if g:
                users_by_grp.setdefault(g, []).append(r.key)
        out: list[dict[str, Any]] = []
        for g in st.groups:
            if not g.name:
                continue
            out.append({
                "name": g.name,
                "origin": self.support_group_origin(g.name),
                "row_count": len(g.rows),
                "users": users_by_grp.get(g.name, []),
                "is_vanilla": self.support_group_is_vanilla(g.name),
                "is_editable": len(g.rows) == len(SUPPORT_STAGE_LABELS) and g.name != SUPPORT_EMPTY_GROUP,
                "preview": self.support_group_max_preview(g.name),
            })
        return out

    def jobs_using_support(self, group_name: str) -> list[str]:
        return [
            r.key for r in self.jobs_table().rows
            if str(r.values.get("支援効果", "") or "") == group_name
        ]

    @staticmethod
    def _coerce_support_s16(field_name: str, raw: Any) -> int:
        if isinstance(raw, bool):
            raise ValueError(f"支援效果字段「{field_name}」必须是整数，不能是布尔值")
        s = str(raw).strip() if raw is not None else ""
        if not s:
            raise ValueError(f"支援效果字段「{field_name}」不能为空")
        try:
            iv = int(s, 0) if isinstance(raw, str) else int(raw)
        except Exception as exc:
            raise ValueError(f"支援效果字段「{field_name}」数值非法: {raw!r}") from exc
        lo, hi = SCALAR_TYPE_BOUNDS["s16"]
        if iv < lo or iv > hi:
            raise ValueError(f"支援效果字段「{field_name}」超出 s16 范围 [{lo}, {hi}]: {iv}")
        return iv

    def update_support_group_rows(
        self,
        group_name: str,
        rows_values: list[dict[str, Any]],
    ) -> list[tuple[int, str]]:
        """Atomically validate (s16 bounds) and update all rows of an existing 支援効果 group."""
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if group_name == SUPPORT_EMPTY_GROUP or not grp.rows:
            raise ValueError(f"支援效果分组「{group_name}」为 0 行空占位组，不可编辑数值")
        if len(grp.rows) != len(SUPPORT_STAGE_LABELS):
            raise ValueError(
                f"支援效果分组「{group_name}」包含异常阶段行数（当前 {len(grp.rows)} 行，正常应为 {len(SUPPORT_STAGE_LABELS)} 行），禁止编辑"
            )
        if len(rows_values) != len(grp.rows):
            raise ValueError(f"支援效果分组「{group_name}」需要 {len(grp.rows)} 个阶段行，收到 {len(rows_values)} 行")

        # Validate every cell before mutating any row (atomic)
        validated: list[dict[str, int]] = []
        for ri, row_in in enumerate(rows_values):
            if not isinstance(row_in, dict):
                raise ValueError(f"第 {ri} 阶段数据格式非法")
            coerced: dict[str, int] = {}
            for k, zh in SUPPORT_STAT_FIELDS:
                if k in row_in:
                    coerced[k] = self._coerce_support_s16(f"Lv{ri}.{zh}", row_in[k])
                else:
                    coerced[k] = int(grp.rows[ri].values.get(k, 0))
            validated.append(coerced)

        changed: list[tuple[int, str]] = []
        for ri, coerced in enumerate(validated):
            r = grp.rows[ri]
            for k, val in coerced.items():
                if int(r.values.get(k, 0)) != val:
                    r.values[k] = val
                    changed.append((ri, k))
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def apply_support_group_delta(
        self,
        group_name: str,
        delta: int,
        *,
        include_lv0: bool = False,
    ) -> list[tuple[int, str]]:
        """Add `delta` to all non-zero (or all) cells across stages of a support group."""
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if group_name == SUPPORT_EMPTY_GROUP or not grp.rows:
            raise ValueError(f"支援效果分组「{group_name}」为 0 行空占位组，不可调整")
        delta_i = self._coerce_support_s16("增量", delta)
        next_rows: list[dict[str, int]] = []
        for ri, r in enumerate(grp.rows):
            vals = {k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS}
            if ri > 0 or include_lv0:
                for k in vals:
                    vals[k] = vals[k] + delta_i
            next_rows.append(vals)
        return self.update_support_group_rows(group_name, next_rows)

    def copy_support_group_values(self, target_name: str, source_name: str) -> list[tuple[int, str]]:
        """Copy all stage stat values from `source_name` into `target_name`."""
        src = self._find_support_group(self.cur_job, source_name)
        if src is None or not src.rows:
            raise ValueError(f"源支援效果分组「{source_name}」不存在或无有效数据行")
        src_rows = [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in src.rows]
        return self.update_support_group_rows(target_name, src_rows)

    def clone_support_group(
        self,
        source_name: str,
        new_name: str,
        *,
        assign_to_jid: str | None = None,
    ) -> str:
        """Clone an existing non-empty 支援効果 group into a new independent group."""
        st = self.support_table()
        if st is None:
            raise RuntimeError("Job.bin 中缺少 支援効果 表")
        src = self._find_support_group(self.cur_job, source_name)
        if src is None:
            raise KeyError(f"找不到源支援效果分组: {source_name!r}")
        if source_name == SUPPORT_EMPTY_GROUP or len(src.rows) != len(SUPPORT_STAGE_LABELS):
            raise ValueError(f"不能从无效或空占位分组「{source_name}」克隆，请选择含 {len(SUPPORT_STAGE_LABELS)} 个阶段的有效支援分组（如 援護、攻勢、魔道）")
        clean_name = str(new_name or "").strip()
        if not clean_name:
            raise ValueError("新支援效果分组名称不能为空")
        if any(ord(ch) < 32 for ch in clean_name):
            raise ValueError("新支援效果分组名称不能包含控制字符")
        if self._find_support_group(self.cur_job, clean_name) is not None:
            raise ValueError(f"支援效果分组「{clean_name}」已存在，请换一个名称")
        target_job_row: gb.Row | None = None
        if assign_to_jid is not None:
            target_job_row = self.find_job_row(assign_to_jid)
            if target_job_row is None:
                raise KeyError(f"找不到要绑定的兵种: {assign_to_jid}")

        cloned = copy.deepcopy(src)
        cloned.name = clean_name
        for r in cloned.rows:
            r.key = clean_name
        st.groups.append(cloned)
        self._reindex_support_groups(st)
        if target_job_row is not None:
            target_job_row.values["支援効果"] = clean_name
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return clean_name

    def undo_support_group(self, group_name: str) -> bool:
        """Undo current-session edits on `group_name` (or delete if added in this session and unused)."""
        st = self.support_table()
        if st is None:
            return False
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            return False
        base_g = self._find_support_group(self.base_job, group_name)
        if base_g is None:
            users = self.jobs_using_support(group_name)
            if users:
                preview = "、".join(f"{self.job_name(j)}({j})" for j in users[:6])
                raise ValueError(
                    f"支援效果分组「{group_name}」为本会话新增，但仍被 {len(users)} 个兵种引用（{preview}）；"
                    "请先将这些兵种切换到其他支援组后再撤销/删除。"
                )
            st.groups.pop(cur_idx)
            self._reindex_support_groups(st)
            self._edit_seq += 1
            self._recompute_dirty_flags()
            return True
        if self._support_rows_sig(st.groups[cur_idx]) == self._support_rows_sig(base_g):
            return False
        st.groups[cur_idx] = copy.deepcopy(base_g)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def restore_support_group_vanilla(self, group_name: str) -> bool:
        """Restore a vanilla 支援効果 group back to vanilla values."""
        st = self.support_table()
        if st is None:
            return False
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            return False
        van_g = self._find_support_group(self.van_job, group_name)
        if van_g is None:
            raise ValueError(f"支援效果分组「{group_name}」不是原版分组，无法恢复原版（如需移除请使用「删除新增组」）")
        if self._support_rows_sig(st.groups[cur_idx]) == self._support_rows_sig(van_g):
            return False
        st.groups[cur_idx] = copy.deepcopy(van_g)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def delete_added_support_group(self, group_name: str) -> None:
        """Delete a non-vanilla (custom/cloned) 支援効果 group if no job references it."""
        st = self.support_table()
        if st is None:
            raise RuntimeError("Job.bin 中缺少 支援効果 表")
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if self.support_group_is_vanilla(group_name):
            raise ValueError(f"原版支援效果分组「{group_name}」不允许删除")
        users = self.jobs_using_support(group_name)
        if users:
            preview = "、".join(f"{self.job_name(j)}({j})" for j in users[:6])
            more = f" 等 {len(users)} 个兵种" if len(users) > 6 else ""
            raise ValueError(
                f"无法删除支援效果分组「{group_name}」：仍有兵种正在引用（{preview}{more}）。\n"
                "请先将这些兵种改绑为其他支援分组后再删除。"
            )
        st.groups.pop(cur_idx)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()
