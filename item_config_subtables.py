"""item_config_subtables.py - Item.bin auxiliary table (shop/lottery/value/category) mixin."""
from __future__ import annotations

from typing import Any

import gamedata_bin as gb
from item_config_models import (
    CATEGORY_TAG_ZH,
    _EXTRA_SPOT_ZH,
    _LOTTERY_EXTRA_ZH,
    _SHOP_SUFFIX_ZH,
)
from skill_config import coerce_field_value


class ItemSubtablesMixin:
    """Accessors, formatters, and mutations for 店 / 抽選 / 価値 / 分類 tables."""

    def shop_group_label(self, group_name: str) -> str:
        if group_name == "G0_RMAP_Reception":
            return "随机地图接待处"
        if group_name.startswith("ヴァンダル商会"):
            base = self._shop_type_msgs.get("MID_Shop_Talimun", "旺达尔商会")
            rest = group_name.removeprefix("ヴァンダル商会").lstrip("_")
            return f"{base} · {rest}" if rest else base
        if group_name.endswith("商人"):
            place = group_name[:-2]
            pzh = _EXTRA_SPOT_ZH.get(place) or self._spot_map.get(place) or place
            return f"{pzh} · 旅行商人"
        if "_" in group_name:
            place, suff = group_name.rsplit("_", 1)
            pzh = _EXTRA_SPOT_ZH.get(place) or self._spot_map.get(place) or place
            szh = _SHOP_SUFFIX_ZH.get(suff, suff)
            return f"{pzh} · {szh}"
        return group_name

    def lottery_group_label(self, group_name: str) -> str:
        if group_name in _LOTTERY_EXTRA_ZH:
            return _LOTTERY_EXTRA_ZH[group_name]
        if "_友好LV_" in group_name:
            animal, lv = group_name.split("_友好LV_", 1)
            azh = _LOTTERY_EXTRA_ZH.get(animal, animal)
            return f"{azh} · 友好度 Lv.{lv}"
        cand_iid = f"IID_{group_name}"
        if self.find_item_row(cand_iid) is not None:
            return self.item_name(cand_iid)
        return group_name

    @staticmethod
    def category_tag_label(tag: str) -> str:
        return CATEGORY_TAG_ZH.get(tag, tag)

    def shops_table(self) -> gb.Table | None:
        return self.cur_bf.table("店")

    def lottery_table(self) -> gb.Table | None:
        return self.cur_bf.table("抽選")

    def value_table(self) -> gb.Table | None:
        return self.cur_bf.table("価値")

    def category_table(self) -> gb.Table | None:
        return self.cur_bf.table("分類")

    def update_shop_row(self, group_name: str, row_idx: int, values: dict[str, Any]) -> None:
        tbl = self.shops_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 店 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到商店分组: {group_name}")
        row = grp.rows[row_idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for k, raw_val in values.items():
            fdef = fmap.get(k)
            if fdef:
                coerced[k] = coerce_field_value(fdef.ftype, raw_val)
        target_items = coerced.get("交換対象", row.values.get("交換対象", []))
        target_counts = coerced.get("交換個数", row.values.get("交換個数", []))
        if len(target_items) != len(target_counts):
            raise ValueError("「交換対象」与「交換個数」数量必须一致")
        for k, val in coerced.items():
            if gb._norm_val(row.values.get(k)) != gb._norm_val(val):
                row.values[k] = val
                self._item_dirty = True
        self._session_rev += 1

    def add_shop_row(self, group_name: str, item_id: str, price: int = 0, stock: int = 0) -> int:
        tbl = self.shops_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 店 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到商店分组: {group_name}")
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_row = gb.Row(
            key=grp.name,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_er + 1,
            extra_q3=0,
            values={
                "名前": "",
                "アイテム": item_id.strip(),
                "販売条件": [],
                "交換対象": [],
                "交換個数": [],
                "値段": coerce_field_value("u16", price),
                "割引率": 0,
                "在庫数": coerce_field_value("u8", stock),
                "章補給": 0,
            },
            in_sheet_tbl=True,
        )
        grp.rows.append(new_row)
        self._item_dirty = True
        self._session_rev += 1
        return len(grp.rows) - 1

    def remove_shop_row(self, group_name: str, row_idx: int) -> None:
        tbl = self.shops_table()
        if tbl is None:
            return
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None or not (0 <= row_idx < len(grp.rows)):
            return
        grp.rows.pop(row_idx)
        for i in range(row_idx, len(grp.rows)):
            grp.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1

    def update_lottery_row(self, group_name: str, row_idx: int, values: dict[str, Any]) -> None:
        tbl = self.lottery_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 抽選 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到抽奖分组: {group_name}")
        row = grp.rows[row_idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for k, raw_val in values.items():
            fdef = fmap.get(k)
            if fdef:
                coerced[k] = coerce_field_value(fdef.ftype, raw_val)
        for k, val in coerced.items():
            if gb._norm_val(row.values.get(k)) != gb._norm_val(val):
                row.values[k] = val
                self._item_dirty = True
        self._session_rev += 1

    def add_lottery_row(self, group_name: str, item_id: str, weight: int = 10, cond: list[str] | None = None) -> int:
        tbl = self.lottery_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 抽選 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到抽奖分组: {group_name}")
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_row = gb.Row(
            key=grp.name,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_er + 1,
            extra_q3=0,
            values={
                "アイテム": item_id.strip(),
                "比重": coerce_field_value("u16", weight),
                "条件": list(cond or []),
            },
            in_sheet_tbl=True,
        )
        grp.rows.append(new_row)
        self._item_dirty = True
        self._session_rev += 1
        return len(grp.rows) - 1

    def remove_lottery_row(self, group_name: str, row_idx: int) -> None:
        tbl = self.lottery_table()
        if tbl is None:
            return
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None or not (0 <= row_idx < len(grp.rows)):
            return
        grp.rows.pop(row_idx)
        for i in range(row_idx, len(grp.rows)):
            grp.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1

    def update_value_row(self, row_idx: int, req_karma: int, scrap_karma: int) -> None:
        tbl = self.value_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 価値 表")
        row = tbl.rows[row_idx]
        row.values["必要因果値"] = coerce_field_value("u16", req_karma)
        row.values["廃棄因果値"] = coerce_field_value("u16", scrap_karma)
        self._item_dirty = True
        self._session_rev += 1
