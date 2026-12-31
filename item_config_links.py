"""item_config_links.py - Cross-table item references, Legion.bin, and crest-resonance mixin."""
from __future__ import annotations

from typing import Any

import gamedata_bin as gb
from skill_config import CREST_CONDITION_MAP, coerce_field_value


class ItemLinkedEntitiesMixin:
    """Local item references, Legion.bin editing, and crest/relic resonance analysis."""

    def find_item_references(self, iid: str) -> dict[str, list[str]]:
        refs: dict[str, list[str]] = {
            "shops": [],
            "lotteries": [],
            "forge_from": [],
            "repair_for": [],
            "convert_from": [],
        }
        if not iid:
            return refs
        shop_tbl = self.shops_table()
        if shop_tbl:
            for g in shop_tbl.groups:
                for i, r in enumerate(g.rows):
                    if r.values.get("アイテム") == iid:
                        refs["shops"].append(
                            f"{self.shop_group_label(g.name)}[{i}] (价={r.values.get('値段', 0)}, 库存={r.values.get('在庫数', 0)})"
                        )
                    elif iid in r.values.get("交換対象", []):
                        refs["shops"].append(
                            f"{self.shop_group_label(g.name)}[{i}] 作为兑换素材 -> {self.item_name(r.values.get('アイテム', ''))}"
                        )
        lot_tbl = self.lottery_table()
        if lot_tbl:
            for g in lot_tbl.groups:
                for i, r in enumerate(g.rows):
                    if r.values.get("アイテム") == iid:
                        refs["lotteries"].append(f"{self.lottery_group_label(g.name)}[{i}] (比重={r.values.get('比重', 0)})")
        for r in self.items_table().rows:
            if r.values.get("錬成先") == iid:
                refs["forge_from"].append(f"{self.item_name(r.key)} ({r.key})")
            if r.values.get("修理素材") == iid:
                refs["repair_for"].append(f"{self.item_name(r.key)} ({r.key})")
            if r.values.get("変換先") == iid:
                refs["convert_from"].append(f"{self.item_name(r.key)} ({r.key})")
        return refs

    def legion_table(self) -> gb.Table | None:
        return self.cur_legion_bf.table("軍団兵") if self.cur_legion_bf else None

    def find_legion_row(self, lid: str) -> gb.Row | None:
        tbl = self.legion_table()
        if tbl is None or not lid:
            return None
        return next((r for r in tbl.rows if r.key == lid), None)

    def legion_name(self, lid: str, name_key: str = "") -> str:
        if not name_key:
            lr = self.find_legion_row(lid)
            if lr is not None:
                name_key = str(lr.values.get("名前", ""))
        return self._legion_msgs.get(name_key, "") or lid.removeprefix("LID_")

    def linked_entity_info(self, row: gb.Row) -> dict[str, Any]:
        info: dict[str, Any] = {"kind": "standard", "skills": [], "lottery": [], "legion": None, "person": None}

        # 1. Linked Legion (IID_G0_Legion_<LID>)
        if row.key.startswith("IID_G0_Legion_"):
            lid = row.key.removeprefix("IID_G0_Legion_")
            lrow = self.find_legion_row(lid)
            if lrow is not None:
                info["kind"] = "legion"
                gambit_sid = str(lrow.values.get("計略", ""))
                extra_sids = list(lrow.values.get("追加スキル", []))
                info["legion"] = {
                    "lid": lid,
                    "name": self.legion_name(lid, str(lrow.values.get("名前", ""))),
                    "help": self._legion_msgs.get(str(lrow.values.get("ヘルプ", "")), ""),
                    "row": lrow,
                    "gambit": self.describe_skill(gambit_sid) if gambit_sid else None,
                    "extra_skills": [d for s in extra_sids if (d := self.describe_skill(s)) is not None],
                }

        # 2. Linked Person (IID_G0_Recruit_* / IID_G0_Dismiss_*)
        elif row.key.startswith(("IID_G0_Recruit_", "IID_G0_Dismiss_")):
            slug = row.key.split("_", 3)[-1]
            pid = f"PID_G0_Recruit_{slug}"
            prow = self._person_rows.get(pid)
            if prow is not None:
                info["kind"] = "person"
                info["person"] = {
                    "pid": pid,
                    "name": self._person_msgs.get(str(prow.values.get("名前", "")), "") or pid,
                    "job": prow.values.get("兵種", ""),
                    "stats": {k: prow.values.get(k, 0) for k in ("HP", "力", "魔力", "技", "速さ", "幸運", "守備", "魔防", "魅力")},
                    "skills": list(prow.values.get("強制スキル", [])),
                }

        # 3. Linked Skills (使用スキル / 付与スキル / 装備スキル / 所持スキル)
        seen_sids: set[str] = set()
        for fld in ("使用スキル", "付与スキル", "装備スキル", "所持スキル"):
            val = row.values.get(fld)
            sids = [val] if isinstance(val, str) else (list(val) if isinstance(val, list) else [])
            for sid in sids:
                if sid and sid not in seen_sids:
                    seen_sids.add(sid)
                    d = self.describe_skill(sid)
                    if d is not None:
                        d["source_field"] = fld
                        info["skills"].append(d)

        # 4. Linked Lottery Group (抽選グループ)
        lgrp_name = str(row.values.get("抽選グループ", ""))
        lot_tbl = self.lottery_table()
        if lgrp_name and lot_tbl:
            grp = next((g for g in lot_tbl.groups if g.name == lgrp_name), None)
            if grp:
                total_w = sum(int(r.values.get("比重", 0)) for r in grp.rows)
                for r in grp.rows:
                    iid = str(r.values.get("アイテム", ""))
                    w = int(r.values.get("比重", 0))
                    pct = (w * 100.0 / total_w) if total_w > 0 else 0.0
                    info["lottery"].append({
                        "iid": iid,
                        "name": self.item_name(iid),
                        "weight": w,
                        "pct": pct,
                        "cond": list(r.values.get("条件", [])),
                    })
                info["lottery_group"] = lgrp_name

        return info

    def crest_weapon_analysis(self, row: gb.Row) -> dict[str, Any]:
        """Analyze WeaponGate, Crest condition IDs, dynamic range, and RelicRecoil for an item."""
        eq = list(row.values.get("装備スキル", []) or [])
        held = list(row.values.get("所持スキル", []) or [])
        art_sid = str(row.values.get("使用スキル", "") or "")
        gates = list(dict.fromkeys(s for s in eq + held if "WeaponGate_" in s))

        art_row = self.find_editable_skill_row(art_sid) if art_sid else None
        art_desc = self.describe_skill(art_sid) if art_sid else None
        cr_row = (
            self.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
            if "SID_G0_TH_WeaponEffect_CreatorRange" in eq
            else None
        )
        has_recoil = "SID_G0_TH_WeaponEffect_RelicRecoil" in eq
        sacred_effects = [s for s in eq if "WeaponEffect_Sacred" in s]

        crest_sources: list[str] = []
        target_crest_sid = None
        if art_desc and art_desc.get("crest_info"):
            target_crest_sid = art_desc["crest_info"][0]
        elif cr_row is not None:
            a1 = int(cr_row.values.get("引数１", 0) or 0)
            if a1 in CREST_CONDITION_MAP:
                target_crest_sid = CREST_CONDITION_MAP[a1][0]
        if target_crest_sid:
            for it in self.items_table().rows:
                if target_crest_sid in (it.values.get("付与スキル", []) or []):
                    crest_sources.append(f"{self.item_name(it.key)} ({it.key})")

        return {
            "has_resonance": bool(art_row is not None or gates or cr_row is not None or has_recoil or sacred_effects),
            "art_sid": art_sid,
            "art_row": art_row,
            "art_desc": art_desc,
            "gates": gates,
            "creator_range_row": cr_row,
            "has_recoil": has_recoil,
            "sacred_effects": sacred_effects,
            "target_crest_sid": target_crest_sid,
            "crest_sources": crest_sources,
        }

    def set_item_recoil_enabled(self, row_idx: int, enabled: bool) -> None:
        row = self.items_table().rows[row_idx]
        eq = list(row.values.get("装備スキル", []) or [])
        recoil = "SID_G0_TH_WeaponEffect_RelicRecoil"
        if enabled and recoil not in eq:
            eq.append(recoil)
            row.values["装備スキル"] = eq
            self._item_dirty = True
            self._session_rev += 1
        elif not enabled and recoil in eq:
            row.values["装備スキル"] = [s for s in eq if s != recoil]
            self._item_dirty = True
            self._session_rev += 1

    def update_legion_row(self, lid: str, updates: dict[str, Any]) -> None:
        tbl = self.legion_table()
        if tbl is None:
            raise ValueError("未加载 Legion.bin")
        row = next((r for r in tbl.rows if r.key == lid), None)
        if row is None:
            raise ValueError(f"Legion.bin 中未找到: {lid}")
        fmap = {f.unique_name: f for f in tbl.fields}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is None:
                continue
            val = coerce_field_value(fdef.ftype, raw_val)
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._legion_dirty = True
        self._session_rev += 1
