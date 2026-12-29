"""person_config_growth.py - Growth.bin learnset/growth-list and default job sync mixin."""
from __future__ import annotations

import copy
from typing import Any

import gamedata_bin as gb
from person_config_models import (
    GROWTH_LIST_CATEGORY_LABELS,
    GROWTH_LIST_DEFAULT_CATS,
    GROWTH_LIST_LEVELS,
    JOB_RANK_LABELS,
    growth_level_sort_key,
    growth_token_to_iid,
    growth_token_to_jid,
    iid_to_growth_token,
    jid_to_growth_token,
)


class PersonGrowthMixin:
    """Growth.bin (技能習得 / 成長リスト) and pre/post default class linkage helpers."""

    def describe_learnset_group(self, lid: str) -> str:
        grp = next((g for g in self.growth_learn_table().groups if g.name == lid), None)
        if grp is None:
            return f"{lid}（未找到分组）"
        if not grp.rows:
            return f"{lid}（空分组）"
        previews: list[str] = []
        for r in grp.rows[:6]:
            sid = str(r.values.get("スキル", ""))
            lvl = int(r.values.get("レベル", 0))
            sname = self.skill_name(sid)
            previews.append(f"Lv.{lvl} {sname}" if lvl else sname)
        tail = f" …等共 {len(grp.rows)} 项" if len(grp.rows) > 6 else f"（共 {len(grp.rows)} 项）"
        return f"{lid}：{', '.join(previews)}{tail}"

    def describe_growth_list(self, glid: str) -> str:
        if not glid:
            return ""
        gtbl = self.growth_list_table()
        grp = next((g for g in gtbl.groups if g.name == glid), None)
        if grp is None or not grp.rows:
            return f"{glid}（未找到职业路线）"
        row0 = next((r for r in grp.rows if int(r.values.get("カテゴリ", -1)) == 0), grp.rows[0])
        cat = int(row0.values.get("カテゴリ", 0))
        steps: list[str] = []
        for col in GROWTH_LIST_LEVELS:
            v = str(row0.values.get(col, "") or "")
            if not v:
                continue
            if cat == 0:
                jname = self.job_name(growth_token_to_jid(v))
                steps.append(f"Lv.{col} {jname}")
            else:
                steps.append(f"Lv.{col} {v}")
        if not steps:
            return f"{glid}（空成长路线）"
        return f"{glid}：{' → '.join(steps[:5])}" + (f" …({len(steps)}阶)" if len(steps) > 5 else "")

    def all_growth_list_ids(self) -> list[str]:
        return [g.name for g in self.growth_list_table().groups if g.name]

    def find_growth_list_group(self, glid: str) -> gb.Group | None:
        if not glid:
            return None
        return next((g for g in self.growth_list_table().groups if g.name == glid), None)

    def growth_list_owners(self, glid: str) -> list[str]:
        if not glid:
            return []
        playable: list[str] = []
        others: list[str] = []
        for r in self.person_table().rows:
            if r.key and r.values.get("成長リスト") == glid:
                if int(r.values.get("通し番号", 0)) > 0:
                    playable.append(r.key)
                else:
                    others.append(r.key)
        return playable + others

    def growth_list_status(self, glid: str) -> str:
        grp = self.find_growth_list_group(glid)
        if grp is None:
            return "missing"
        cur_vals = [r.values for r in grp.rows]
        if glid not in self._base_growth_list_map or cur_vals != self._base_growth_list_map[glid]:
            return "unsaved"
        if glid not in self._van_growth_list_map:
            return "mod_added"
        if cur_vals != self._van_growth_list_map[glid]:
            return "mod_modified"
        return "vanilla"

    def growth_list_steps(self, glid: str, category: int | None = None) -> list[dict[str, Any]]:
        grp = self.find_growth_list_group(glid)
        if grp is None:
            return []
        steps: list[dict[str, Any]] = []
        for r in grp.rows:
            cat = int(r.values.get("カテゴリ", 0))
            if category is not None and cat != category:
                continue
            for col in GROWTH_LIST_LEVELS:
                tok = str(r.values.get(col, "") or "").strip()
                if not tok:
                    continue
                if cat == 0:
                    full_id = growth_token_to_jid(tok)
                    meta = self.job_meta(full_id)
                    cname = meta["name"]
                    rank_lbl = JOB_RANK_LABELS.get(meta["rank"], f"阶{meta['rank']}")
                    sex_lbl = {0: "通用", 1: "男", 2: "女"}.get(meta["sex"], str(meta["sex"]))
                    detail = f"{rank_lbl} · {sex_lbl}" + (f" · 坐骑" if meta["mount"] else "")
                elif cat in (4, 5, 6, 7, 8):
                    if tok == "なし":
                        full_id = ""
                        cname = "なし (清空槽位)"
                        detail = "自动成长到此等级时清空该装备槽"
                    else:
                        full_id = growth_token_to_iid(tok)
                        d = self.describe_item(full_id)
                        cname = d["name"]
                        detail = d["summary"]
                elif cat == 2:
                    full_id = ""
                    cname = f"坐骑阶段 {tok}"
                    detail = "乗り物成长阶段"
                else:
                    full_id = ""
                    cname = tok
                    detail = f"类别 {cat}"
                steps.append({
                    "category": cat,
                    "level": col,
                    "level_num": growth_level_sort_key(col),
                    "token": tok,
                    "full_id": full_id,
                    "cname": cname,
                    "detail": detail,
                })
        steps.sort(key=lambda x: (x["level_num"], x["category"]))
        return steps

    def _clone_growth_group(self, tbl: gb.Table, src_name: str, new_name: str) -> gb.Group:
        existing = next((g for g in tbl.groups if g.name == new_name), None)
        if existing is not None:
            return existing
        src_g = next((g for g in tbl.groups if g.name == src_name), None)
        if src_g is None:
            src_g = next((g for g in tbl.groups if g.rows), tbl.groups[0])
        new_g = copy.deepcopy(src_g)
        new_g.name = new_name
        new_g.idx = len(tbl.groups)
        max_excel = max(
            [g.excel_row for g in tbl.groups] + [r.excel_row for g in tbl.groups for r in g.rows],
            default=0,
        )
        new_g.excel_row = max_excel + 1
        for i, r in enumerate(new_g.rows):
            r.key = new_name
            r.idx = i
            r.excel_row = max_excel + 2 + i
        tbl.groups.append(new_g)
        return new_g

    def add_learnset_entry(
        self,
        lid_group: str,
        *,
        level: int,
        prof_type: int,
        prof_level: int,
        skill_id: str,
    ) -> None:
        self._absorb_live_skill_keys()
        ltbl = self.growth_learn_table()
        grp = next((g for g in ltbl.groups if g.name == lid_group), None)
        if grp is None:
            raise KeyError(f"找不到技能习得分组: {lid_group}")
        max_excel = max(
            [g.excel_row for g in ltbl.groups] + [r.excel_row for g in ltbl.groups for r in g.rows],
            default=0,
        )
        row = gb.Row(
            key=lid_group,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_excel + 1,
            extra_q3=0,
            values={
                "レベル": int(level),
                "技能タイプ": int(prof_type),
                "技能レベル": int(prof_level),
                "スキル": skill_id,
                "必要条件": [],
            },
            in_sheet_tbl=False,
        )
        grp.rows.append(row)
        self.dirty_bins["growth"] = True
        self._edit_seq += 1

    def remove_learnset_entry(self, lid_group: str, row_idx_in_group: int) -> None:
        ltbl = self.growth_learn_table()
        grp = next((g for g in ltbl.groups if g.name == lid_group), None)
        if grp is None or not (0 <= row_idx_in_group < len(grp.rows)):
            return
        grp.rows.pop(row_idx_in_group)
        for i, r in enumerate(grp.rows):
            r.idx = i
        self.dirty_bins["growth"] = True
        self._edit_seq += 1

    def ensure_growth_list_group(self, glid: str, *, template_glid: str | None = None) -> gb.Group:
        glid = glid.strip()
        if not glid:
            raise ValueError("成長リスト 分组名不能为空")
        if not glid.startswith("GLID_"):
            glid = f"GLID_{glid}"
        gtbl = self.growth_list_table()
        existing = self.find_growth_list_group(glid)
        if existing is not None:
            return existing
        if template_glid and self.find_growth_list_group(template_glid) is not None:
            grp = self._clone_growth_group(gtbl, template_glid, glid)
        else:
            max_excel = max(
                [g.excel_row for g in gtbl.groups] + [r.excel_row for g in gtbl.groups for r in g.rows],
                default=0,
            )
            grp = gb.Group(
                name=glid,
                idx=len(gtbl.groups),
                sub_flag=0,
                excel_row=max_excel + 1,
                extra_q3=0,
                rows=[],
            )
            for idx, cat in enumerate(GROWTH_LIST_DEFAULT_CATS):
                vals: dict[str, Any] = {"カテゴリ": cat}
                for col in GROWTH_LIST_LEVELS:
                    vals[col] = ""
                grp.rows.append(
                    gb.Row(
                        key=glid,
                        idx=idx,
                        kind_flag=1,
                        sub_flag=1,
                        excel_row=max_excel + 2 + idx,
                        extra_q3=0,
                        values=vals,
                        in_sheet_tbl=False,
                    )
                )
            gtbl.groups.append(grp)
        self.dirty_bins["growth"] = True
        self._edit_seq += 1
        return grp

    def clone_growth_list_group(
        self,
        src_glid: str,
        new_glid: str,
        *,
        assign_to_pid: str | None = None,
    ) -> gb.Group:
        new_glid = new_glid.strip()
        if not new_glid:
            raise ValueError("新成长表名称不能为空")
        if not new_glid.startswith("GLID_"):
            new_glid = f"GLID_{new_glid}"
        if self.find_growth_list_group(new_glid) is not None:
            raise ValueError(f"成长表 {new_glid} 已存在")
        gtbl = self.growth_list_table()
        tpl = src_glid.strip() or "GLID_カイ"
        if self.find_growth_list_group(tpl) is None:
            grp = self.ensure_growth_list_group(new_glid)
        else:
            grp = self._clone_growth_group(gtbl, tpl, new_glid)
        self.dirty_bins["growth"] = True
        self._edit_seq += 1
        if assign_to_pid:
            self.update_person_row(assign_to_pid, {"成長リスト": new_glid})
        return grp

    def _ensure_growth_list_cat_row(self, grp: gb.Group, category: int) -> gb.Row:
        row = next((r for r in grp.rows if int(r.values.get("カテゴリ", -1)) == category), None)
        if row is not None:
            return row
        gtbl = self.growth_list_table()
        max_excel = max(
            [g.excel_row for g in gtbl.groups] + [r.excel_row for g in gtbl.groups for r in g.rows],
            default=0,
        )
        vals: dict[str, Any] = {"カテゴリ": int(category)}
        for col in GROWTH_LIST_LEVELS:
            vals[col] = ""
        row = gb.Row(
            key=grp.name,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_excel + 1,
            extra_q3=0,
            values=vals,
            in_sheet_tbl=False,
        )
        grp.rows.append(row)
        return row

    def set_growth_list_step(self, glid: str, category: int, level_col: str, value: str) -> None:
        if level_col not in GROWTH_LIST_LEVELS:
            raise ValueError(f"无效成长等级列: {level_col} (应为 1~79 或 80～)")
        if category not in GROWTH_LIST_CATEGORY_LABELS:
            raise ValueError(f"无效成长表类别: {category}")
        grp = self.find_growth_list_group(glid)
        if grp is None:
            raise KeyError(f"未找到成长表分组: {glid}")
        row = self._ensure_growth_list_cat_row(grp, category)
        raw = value.strip()
        if not raw:
            norm = ""
        elif category == 0:
            norm = jid_to_growth_token(raw)
        elif category in (4, 5, 6, 7, 8):
            norm = iid_to_growth_token(raw)
        else:
            norm = raw
        if row.values.get(level_col) != norm:
            row.values[level_col] = norm
            self.dirty_bins["growth"] = True
            self._edit_seq += 1

    def remove_growth_list_step(self, glid: str, category: int, level_col: str) -> None:
        grp = self.find_growth_list_group(glid)
        if grp is None or level_col not in GROWTH_LIST_LEVELS:
            return
        row = next((r for r in grp.rows if int(r.values.get("カテゴリ", -1)) == category), None)
        if row is not None and row.values.get(level_col, ""):
            row.values[level_col] = ""
            self.dirty_bins["growth"] = True
            self._edit_seq += 1

    def revert_growth_list_group(self, glid: str) -> None:
        gtbl = self.growth_list_table()
        bg = self.base_bins["growth"].table("成長リスト")
        assert bg is not None
        base_grp = next((g for g in bg.groups if g.name == glid), None)
        if base_grp is None:
            for i, g in enumerate(gtbl.groups):
                if g.name == glid:
                    gtbl.groups.pop(i)
                    for j, gg in enumerate(gtbl.groups):
                        gg.idx = j
                    self.dirty_bins["growth"] = True
                    self._edit_seq += 1
                    return
            raise ValueError(f"未找到可还原的成长表: {glid}")
        cur_grp = self.find_growth_list_group(glid)
        if cur_grp is None:
            gtbl.groups.append(copy.deepcopy(base_grp))
        else:
            cur_grp.rows = copy.deepcopy(base_grp.rows)
        self.dirty_bins["growth"] = True
        self._edit_seq += 1

    def update_person_default_jobs(
        self,
        pid: str,
        *,
        pre_jobs: list[str] | None = None,
        post_jobs: list[str] | None = None,
        auto_dismount: bool = False,
    ) -> dict[str, list[str]]:
        row = self.find_person_row(pid)
        if row is None:
            raise KeyError(f"未找到角色: {pid}")
        updates: dict[str, Any] = {}
        if pre_jobs is not None:
            cleaned = [j.split(" — ", 1)[0].strip() for j in pre_jobs if j.strip()]
            updates["前期デフォルト兵種"] = self.expand_jobs_with_dismounts(cleaned) if auto_dismount else list(dict.fromkeys(cleaned))
        if post_jobs is not None:
            cleaned = [j.split(" — ", 1)[0].strip() for j in post_jobs if j.strip()]
            updates["後期デフォルト兵種"] = self.expand_jobs_with_dismounts(cleaned) if auto_dismount else list(dict.fromkeys(cleaned))
        if updates:
            self.update_person_row(pid, updates)
        return {
            "pre": list(row.values.get("前期デフォルト兵種") or []),
            "post": list(row.values.get("後期デフォルト兵種") or []),
        }

    def derive_default_jobs_from_growth(
        self,
        pid: str,
        *,
        pre_max_level: int = 10,
        post_max_level: int = 35,
        include_dismount: bool = True,
        include_start_job: bool = True,
    ) -> dict[str, list[str]]:
        row = self.find_person_row(pid)
        if row is None:
            raise KeyError(f"未找到角色: {pid}")
        glid = str(row.values.get("成長リスト", "") or "")
        steps = self.growth_list_steps(glid, category=0) if glid else []
        pre: list[str] = []
        post: list[str] = []
        for st in steps:
            jid = st["full_id"]
            if not jid:
                continue
            lvl = int(st["level_num"])
            if lvl <= pre_max_level and jid not in pre:
                pre.append(jid)
            if lvl <= post_max_level and jid not in post:
                post.append(jid)
        start_job = str(row.values.get("兵種", "") or "")
        if include_start_job and start_job and start_job != "JID_無し":
            if "JID_無職" not in pre and "JID_無職" in self._job_names:
                pre.insert(0, "JID_無職")
            if start_job not in pre:
                pre.append(start_job)
            if start_job not in post:
                post.append(start_job)
        for j in pre:
            if j not in post:
                post.append(j)
        if include_dismount:
            pre = self.expand_jobs_with_dismounts(pre)
            post = self.expand_jobs_with_dismounts(post)
        return {"pre": pre, "post": post}

    def sync_default_jobs_from_growth(
        self,
        pid: str,
        *,
        pre_max_level: int = 10,
        post_max_level: int = 35,
        include_dismount: bool = True,
        include_start_job: bool = True,
    ) -> dict[str, list[str]]:
        derived = self.derive_default_jobs_from_growth(
            pid,
            pre_max_level=pre_max_level,
            post_max_level=post_max_level,
            include_dismount=include_dismount,
            include_start_job=include_start_job,
        )
        return self.update_person_default_jobs(
            pid,
            pre_jobs=derived["pre"],
            post_jobs=derived["post"],
            auto_dismount=False,
        )
