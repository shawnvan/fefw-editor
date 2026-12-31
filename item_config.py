"""item_config.py - Item.bin browser, editor, cross-reference & export engine."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
from typing import Any

import fefw_core as core
import gamedata_bin as gb
from item_config_io import ItemExportIoMixin
from item_config_links import ItemLinkedEntitiesMixin
from item_config_models import (
    CATEGORY_TAG_ZH,
    CORE_WEAPON_FIELDS,
    DEFAULT_MYMOD_DIR,
    EFFECT_FIELDS,
    EQUIP_BONUS_FIELDS,
    FLAG_BITS,
    HERE,
    ITEM_FIELD_ZH,
    ITEM_FILTER_CATEGORIES,
    ITEM_KIND_LABELS,
    ITEM_USE_LABELS,
    PROF_FIELDS,
    SKILL_ARRAY_FIELDS,
    ItemRowStatus,
    _EXTRA_SPOT_ZH,
    _LOTTERY_EXTRA_ZH,
    _SHOP_SUFFIX_ZH,
    classify_item,
    default_mod_dir,
)
from item_config_subtables import ItemSubtablesMixin
import mod_project as mp
import mod_session_base as msb
import msbt
import skill_config as skc

SKILL_RANGE_ZH = skc.SKILL_RANGE_ZH
_BUILTIN_SKILL_ZH = skc._BUILTIN_SKILL_ZH

# Custom G0 condition IDs evaluated in Skill.bin (`引数１` when `対象 == 3`)
CREST_CONDITION_MAP = skc.CREST_CONDITION_MAP

_ARG_TAG_RE = skc._ARG_TAG_RE
_sha256_bytes = msb.sha256_bytes
_backup_file = msb.backup_file
_decode_arg_text = skc._decode_arg_text
_has_cjk = skc._has_cjk
format_help_preview = skc.format_help_preview
coerce_field_value = skc.coerce_field_value


def _update_segments_for_edited_text(
    orig_segs: list[str | int],
    new_text: str,
    *,
    default_encode_new_tags: bool,
) -> list[str | int]:
    """Delegate to shared `msbt.update_segments_for_edited_text`."""
    return msbt.update_segments_for_edited_text(
        orig_segs,
        new_text,
        default_encode_new_tags=default_encode_new_tags,
    )


class ItemConfigSession(
    skc.SkillSessionMixin,
    ItemSubtablesMixin,
    ItemLinkedEntitiesMixin,
    ItemExportIoMixin,
):
    """Interactive Item.bin + Item.msbt.zst browser, editor, and exporter."""

    def __init__(self, vanilla_root: Path, mod_root: Path | None = None):
        self.vanilla_root = vanilla_root
        self.van_gd = mp._find_vanilla_gamedata(vanilla_root)

        self.mod_input_root = mod_root
        self.mod_data_root = mp.resolve_mod_data_root(mod_root) if mod_root else None
        self.mod_gd = mp.resolve_mod_gamedata_dir(mod_root) if mod_root else None
        self.mod_pack_root = self._detect_mod_pack_root(self.mod_data_root)

        self.van_item_path = self.van_gd / "Item.bin"
        self.mod_item_path = (
            self.mod_gd / "Item.bin"
            if (self.mod_gd and (self.mod_gd / "Item.bin").is_file())
            else None
        )

        self.van_bf: gb.BinFile = gb.read_bin(self.van_item_path)
        self.base_bf: gb.BinFile = (
            gb.read_bin(self.mod_item_path) if self.mod_item_path else self.van_bf
        )
        self.cur_bf: gb.BinFile = copy.deepcopy(self.base_bf)

        # Indexes for fast status & revert lookup
        self._van_item_map: dict[str, tuple[int, gb.Row]] = {}
        self._base_item_map: dict[str, tuple[int, gb.Row]] = {}
        self._rebuild_baseline_maps()

        # Localized catalogs (layered: mod MSBT > vanilla MSBT > json fallback)
        cn_path = HERE / "chinese_names.json"
        self._cn: dict[str, dict[str, str]] = (
            json.loads(cn_path.read_text(encoding="utf-8")) if cn_path.is_file() else {}
        )
        self._item_ids = self._load_json(HERE / "item_ids.json")
        self._skill_ids = self._load_json(HERE / "skill_ids.json")

        self.van_item_msg_path = self._find_msg_file(vanilla_root, "Item.msbt.zst", prefer_mod=False)
        self.mod_item_msg_path = self._find_msg_file(vanilla_root, "Item.msbt.zst", prefer_mod=True)
        self.item_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_item_msg_path))
            if self.mod_item_msg_path and self.mod_item_msg_path.is_file()
            else None
        )
        self._base_item_msgs: dict[str, str] = (
            self._read_doc_texts(self.item_msg_doc) if self.item_msg_doc else {}
        )
        self._base_item_msgs_plain: dict[str, str] = (
            self.item_msg_doc.get_texts(preserve_args=False) if self.item_msg_doc else {}
        )
        self._base_item_arg_labels: set[str] = (
            self.item_msg_doc.arg_labels() if self.item_msg_doc else set()
        )
        self._base_item_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(self.item_msg_doc) if self.item_msg_doc else {}
        )
        van_msg_doc = (
            msbt.load_doc(str(self.van_item_msg_path))
            if self.van_item_msg_path and self.van_item_msg_path.is_file()
            else None
        )
        self._van_item_msgs: dict[str, str] = (
            self._read_doc_texts(van_msg_doc) if van_msg_doc is not None else {}
        )
        self._van_item_msgs_plain: dict[str, str] = (
            van_msg_doc.get_texts(preserve_args=False) if van_msg_doc is not None else {}
        )
        self._van_item_arg_labels: set[str] = (
            van_msg_doc.arg_labels() if van_msg_doc is not None else set()
        )
        self._van_item_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(van_msg_doc) if van_msg_doc is not None else {}
        )

        self._skill_msgs: dict[str, str] = {}
        self._skill_rows: dict[str, gb.Row] = {}
        self._skill_dlc_rows: list[tuple[str, gb.Row]] = []
        self.van_skill_path = self.van_gd / "Skill.bin"
        self.mod_skill_path = (
            self.mod_gd / "Skill.bin"
            if (self.mod_gd and (self.mod_gd / "Skill.bin").is_file())
            else None
        )
        self.van_skill_bf: gb.BinFile | None = (
            gb.read_bin(self.van_skill_path) if self.van_skill_path.is_file() else None
        )
        self.base_skill_bf: gb.BinFile | None = (
            gb.read_bin(self.mod_skill_path) if self.mod_skill_path else self.van_skill_bf
        )
        self.cur_skill_bf: gb.BinFile | None = (
            copy.deepcopy(self.base_skill_bf) if self.base_skill_bf else None
        )
        self._van_skill_map: dict[str, tuple[int, gb.Row]] = {}
        self._base_skill_map: dict[str, tuple[int, gb.Row]] = {}
        self._skill_origin_cache: dict[str, str] = {}
        self._rebuild_skill_baseline_maps()

        self.van_skill_msg_path = self._find_msg_file(vanilla_root, "Skill.msbt.zst", prefer_mod=False)
        self.mod_skill_msg_path = self._find_msg_file(vanilla_root, "Skill.msbt.zst", prefer_mod=True)
        self.skill_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_skill_msg_path))
            if self.mod_skill_msg_path and self.mod_skill_msg_path.is_file()
            else None
        )
        self._base_skill_msgs: dict[str, str] = (
            self._read_doc_texts(self.skill_msg_doc) if self.skill_msg_doc else {}
        )
        self._base_skill_msgs_plain: dict[str, str] = (
            self.skill_msg_doc.get_texts(preserve_args=False) if self.skill_msg_doc else {}
        )
        self._base_skill_arg_labels: set[str] = (
            self.skill_msg_doc.arg_labels() if self.skill_msg_doc else set()
        )
        self._base_skill_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(self.skill_msg_doc) if self.skill_msg_doc else {}
        )
        van_skill_msg_doc = (
            msbt.load_doc(str(self.van_skill_msg_path))
            if self.van_skill_msg_path and self.van_skill_msg_path.is_file()
            else None
        )
        self._van_skill_msgs: dict[str, str] = (
            self._read_doc_texts(van_skill_msg_doc) if van_skill_msg_doc is not None else {}
        )
        self._van_skill_msgs_plain: dict[str, str] = (
            van_skill_msg_doc.get_texts(preserve_args=False) if van_skill_msg_doc is not None else {}
        )
        self._van_skill_arg_labels: set[str] = (
            van_skill_msg_doc.arg_labels() if van_skill_msg_doc is not None else set()
        )
        self._van_skill_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(van_skill_msg_doc) if van_skill_msg_doc is not None else {}
        )

        self.all_skills: list[tuple[str, str, str]] = []
        self._load_skills()

        self._spot_map: dict[str, str] = {}
        self._shop_type_msgs: dict[str, str] = {}
        self._load_spot_and_shop_names()

        self.van_legion_path = self.van_gd / "Legion.bin"
        self.mod_legion_path = (
            self.mod_gd / "Legion.bin"
            if (self.mod_gd and (self.mod_gd / "Legion.bin").is_file())
            else None
        )
        self.van_legion_bf: gb.BinFile | None = (
            gb.read_bin(self.van_legion_path) if self.van_legion_path.is_file() else None
        )
        self.base_legion_bf: gb.BinFile | None = (
            gb.read_bin(self.mod_legion_path) if self.mod_legion_path else self.van_legion_bf
        )
        self.cur_legion_bf: gb.BinFile | None = (
            copy.deepcopy(self.base_legion_bf) if self.base_legion_bf else None
        )
        self._legion_msgs: dict[str, str] = {}
        self._load_legion_msgs()

        self._person_rows: dict[str, gb.Row] = {}
        self._person_msgs: dict[str, str] = {}
        self._live_companion_bins_provider: Any = None
        self._load_persons()

        self._file_revs: dict[str, int] = {}
        self._item_dirty_flag = False
        self._msg_dirty_flag = False
        self._legion_dirty_flag = False
        self._skill_dirty_flag = False
        self._skill_msg_dirty_flag = False
        self._deleted_item_ids: set[str] = set()
        self._removed_item_rows: dict[str, gb.Row] = {}
        self._deleted_skill_ids: set[str] = set()
        self._base_disk_sha: dict[str, str | None] = self._snapshot_base_disk_shas()
        self._session_rev = 1
        self._exported_romfs_files: dict[tuple[int, int], dict[str, str | None]] = {}
        self._exported_project_files: dict[tuple[int, int], dict[str, str | None]] = {}
        self._own_deleted_project_keys: dict[tuple[int, int], dict[str, str]] = {}

    def _bump_file_rev(self, rel: str) -> None:
        self._file_revs[rel] = self._file_revs.get(rel, 0) + 1

    @property
    def _item_dirty(self) -> bool:
        return self._item_dirty_flag

    @_item_dirty.setter
    def _item_dirty(self, value: bool) -> None:
        nv = bool(value)
        if nv or nv != self._item_dirty_flag:
            self._bump_file_rev("Item.bin")
        self._item_dirty_flag = nv

    @property
    def _legion_dirty(self) -> bool:
        return self._legion_dirty_flag

    @_legion_dirty.setter
    def _legion_dirty(self, value: bool) -> None:
        nv = bool(value)
        if nv or nv != self._legion_dirty_flag:
            self._bump_file_rev("Legion.bin")
        self._legion_dirty_flag = nv

    @property
    def _skill_dirty(self) -> bool:
        return self._skill_dirty_flag

    @_skill_dirty.setter
    def _skill_dirty(self, value: bool) -> None:
        nv = bool(value)
        if nv or nv != self._skill_dirty_flag:
            self._bump_file_rev("Skill.bin")
        self._skill_dirty_flag = nv

    @property
    def _msg_dirty(self) -> bool:
        return self._msg_dirty_flag

    @_msg_dirty.setter
    def _msg_dirty(self, value: bool) -> None:
        nv = bool(value)
        if nv or nv != self._msg_dirty_flag:
            self._bump_file_rev("Item.msbt.zst")
        self._msg_dirty_flag = nv

    @property
    def _skill_msg_dirty(self) -> bool:
        return self._skill_msg_dirty_flag

    @_skill_msg_dirty.setter
    def _skill_msg_dirty(self, value: bool) -> None:
        nv = bool(value)
        if nv or nv != self._skill_msg_dirty_flag:
            self._bump_file_rev("Skill.msbt.zst")
        self._skill_msg_dirty_flag = nv

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    @staticmethod
    def _detect_mod_pack_root(data_root: Path | None) -> Path | None:
        return msb.detect_g0_pack_root_loose(data_root)

    def is_g0_mod(self) -> bool:
        return self.mod_pack_root is not None and self.mod_data_root is not None and (
            self.mod_data_root.name.lower() == "g0-data"
            or (self.mod_data_root / "resources.bin").is_file()
            or (self.mod_pack_root / "resource-manifest.json").is_file()
        )

    def _find_msg_file(self, vanilla_root: Path, filename: str, *, prefer_mod: bool) -> Path | None:
        if prefer_mod and self.mod_data_root:
            cand = self.mod_data_root / "Msg" / "CNzh" / filename
            if cand.is_file():
                return cand
        van_dir = mp._find_vanilla_msg_dir(vanilla_root, "CNzh")
        if van_dir and (van_dir / filename).is_file():
            return van_dir / filename
        fallback = HERE / "CNzh" / filename
        return fallback if fallback.is_file() else None

    @staticmethod
    def _read_doc_texts(doc: msbt.MsbtDocument) -> dict[str, str]:
        return {label: _decode_arg_text(doc, label) for label in doc.labels}

    @staticmethod
    def _read_doc_arg_segments(doc: msbt.MsbtDocument) -> dict[str, list[str | int]]:
        if doc.utf16:
            return {}
        out: dict[str, list[str | int]] = {}
        for label in doc.arg_labels():
            idx = doc.labels[label]
            try:
                out[label] = msbt.split_utf8_arg_segments(doc.txt_entries[idx])
            except ValueError:
                continue
        return out

    def _rebuild_baseline_maps(self) -> None:
        vt = self.van_bf.table("アイテム")
        bt = self.base_bf.table("アイテム")
        self._van_item_map = {r.key: (i, r) for i, r in enumerate(vt.rows)} if vt else {}
        self._base_item_map = {r.key: (i, r) for i, r in enumerate(bt.rows)} if bt else {}

    def _load_spot_and_shop_names(self) -> None:
        spot_msg_p = self._find_msg_file(self.vanilla_root, "Spot.msbt.zst", prefer_mod=False)
        spot_msgs = msbt.read(str(spot_msg_p)) if spot_msg_p and spot_msg_p.is_file() else {}
        gmap_p = self.van_gd / "Gmap.bin"
        if gmap_p.is_file():
            tbl = gb.read_bin(gmap_p).table("スポット")
            if tbl:
                for r in tbl.rows:
                    zh = spot_msgs.get(r.values.get("名前", ""), "")
                    if zh:
                        self._spot_map[r.key] = zh
        fac_p = self._find_msg_file(self.vanilla_root, "System_Facility.msbt.zst", prefer_mod=False)
        if fac_p and fac_p.is_file():
            self._shop_type_msgs = msbt.read(str(fac_p))

    def _load_legion_msgs(self) -> None:
        van_lm = self._find_msg_file(self.vanilla_root, "Legion.msbt.zst", prefer_mod=False)
        mod_lm = self._find_msg_file(self.vanilla_root, "Legion.msbt.zst", prefer_mod=True)
        if van_lm and van_lm.is_file():
            self._legion_msgs.update(msbt.read(str(van_lm)))
        if mod_lm and mod_lm.is_file() and mod_lm != van_lm:
            self._legion_msgs.update(msbt.read(str(mod_lm)))

    def _load_persons(self) -> None:
        van_pm = self._find_msg_file(self.vanilla_root, "Person.msbt.zst", prefer_mod=False)
        mod_pm = self._find_msg_file(self.vanilla_root, "Person.msbt.zst", prefer_mod=True)
        if van_pm and van_pm.is_file():
            self._person_msgs.update(msbt.read(str(van_pm)))
        if mod_pm and mod_pm.is_file() and mod_pm != van_pm:
            self._person_msgs.update(msbt.read(str(mod_pm)))
        pbin = None
        if self.mod_gd and (self.mod_gd / "Person.bin").is_file():
            pbin = self.mod_gd / "Person.bin"
        elif (self.van_gd / "Person.bin").is_file():
            pbin = self.van_gd / "Person.bin"
        if pbin is not None:
            tbl = gb.read_bin(pbin).table("個人")
            if tbl:
                self._person_rows = {r.key: r for r in tbl.rows if r.key}

    def msg_text(self, label: str) -> str:
        if not label:
            return ""
        if self.item_msg_doc is not None and label in self.item_msg_doc.labels:
            return _decode_arg_text(self.item_msg_doc, label)
        return self._van_item_msgs.get(label, "")

    @staticmethod
    def _update_doc_msg_text(
        doc: msbt.MsbtDocument | None,
        van_arg_labels: set[str],
        label: str,
        text: str,
    ) -> bool:
        if not label or doc is None:
            return False
        cur = _decode_arg_text(doc, label)
        if cur == text and label in doc.labels:
            return False
        default_enc = (label in van_arg_labels) or ("_H_" in label)
        if not doc.utf16 and label in doc.labels:
            blob = doc.txt_entries[doc.labels[label]]
            if msbt.has_utf8_arg_tags(blob) or _ARG_TAG_RE.search(cur):
                orig_segs: list[str | int] | None = None
                try:
                    orig_segs = msbt.split_utf8_arg_segments(blob)
                except ValueError:
                    orig_segs = None
                if orig_segs is not None:
                    new_segs = _update_segments_for_edited_text(
                        orig_segs, text, default_encode_new_tags=default_enc,
                    )
                    doc.set_segments(label, new_segs)
                    return True
        doc.set_text(label, text, encode_args=default_enc)
        return True

    def set_msg_text(self, label: str, text: str) -> None:
        if self._update_doc_msg_text(self.item_msg_doc, self._van_item_arg_labels, label, text):
            self._msg_dirty = True
            self._session_rev += 1

    def item_name(self, iid: str, name_key: str = "") -> str:
        if not iid:
            return ""
        if not name_key:
            row = self.find_item_row(iid)
            if row is not None:
                name_key = str(row.values.get("名前", ""))
        if name_key:
            t = self.msg_text(name_key)
            if t:
                return t
        h = f"{core.id_hash(iid):08x}"
        zh = self._cn.get("items", {}).get(h, "")
        if zh:
            return zh
        meta = self._item_ids.get(h, {})
        return meta.get("en") or meta.get("jp") or iid.removeprefix("IID_")

    def item_help_preview(self, row: gb.Row) -> str:
        hlabel = str(row.values.get("ヘルプ", ""))
        tmpl = self.msg_text(hlabel)
        args = [str(x) for x in row.values.get("引数0", [])]
        return format_help_preview(tmpl, args)

    @staticmethod
    def field_label(fname: str) -> str:
        return ITEM_FIELD_ZH.get(fname, fname)

    def items_table(self) -> gb.Table:
        tbl = self.cur_bf.table("アイテム")
        if tbl is None:
            raise ValueError("Item.bin 缺少 アイテム 表")
        return tbl

    def find_item_row(self, iid: str) -> gb.Row | None:
        for r in self.items_table().rows:
            if r.key == iid:
                return r
        return None

    def item_picker_entries(self) -> list[tuple[str, str, str, str]]:
        out: list[tuple[str, str, str, str]] = []
        for r in self.items_table().rows:
            if not r.key or r.key.startswith(">") or r.key == "IID_無し":
                continue
            zh = self.item_name(r.key, str(r.values.get("名前", "")))
            fg, kl = classify_item(r.key, int(r.values.get("種類", 15)), int(r.values.get("用途", 0)))
            out.append((r.key, zh, fg, kl))
        return out

    def row_status(self, row_idx: int) -> ItemRowStatus:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        zh = self.item_name(row.key, str(row.values.get("名前", "")))
        fg, kl = classify_item(row.key, int(row.values.get("種類", 15)), int(row.values.get("用途", 0)))

        v_entry = self._van_item_map.get(row.key)
        b_entry = self._base_item_map.get(row.key)

        if b_entry is None:
            origin = "mod_added"
            session_edited = True
        else:
            if v_entry is None:
                origin = "mod_added"
            elif gb._row_diff(v_entry[1], b_entry[1]):
                origin = "mod_modified"
            else:
                origin = "vanilla"
                # Detect mod modifications that only altered MSBT text/placeholders
                if self._base_item_msgs:
                    for lbl_field in ("名前", "ヘルプ"):
                        lbl = str(b_entry[1].values.get(lbl_field, ""))
                        if not lbl:
                            continue
                        if lbl in self._van_item_msgs:
                            if lbl in self._base_item_msgs and self._base_item_msgs[lbl] != self._van_item_msgs[lbl]:
                                origin = "mod_modified"
                                break
                        elif lbl in self._base_item_msgs:
                            origin = "mod_modified"
                            break
            session_edited = bool(gb._row_diff(b_entry[1], row))

        # Check if associated MSBT name/help was edited in session
        if not session_edited and self.item_msg_doc is not None:
            for lbl_field in ("名前", "ヘルプ"):
                lbl = str(row.values.get(lbl_field, ""))
                if lbl and self.msg_text(lbl) != self._base_item_msgs.get(lbl, ""):
                    session_edited = True
                    break

        return ItemRowStatus(
            row_idx=row_idx,
            key=row.key,
            zh_name=zh,
            filter_cat=fg,
            kind_label=kl,
            origin_status=origin,
            session_edited=session_edited,
        )

    def vanilla_row_for(self, key: str) -> gb.Row | None:
        ent = self._van_item_map.get(key)
        return ent[1] if ent else None

    def base_row_for(self, key: str) -> gb.Row | None:
        ent = self._base_item_map.get(key)
        return ent[1] if ent else None

    def find_shared_item_text_users(self, label, field="名前"):
        return tuple(r.key for r in self.items_table().rows if label and r.values.get(field) == label)

    def fork_item_text_label(self, row_idx_or_iid, field="名前", *, initial_text=None):
        from mod_ref_guard import fork_text
        label = fork_text(self.items_table().rows, self.item_msg_doc, row_idx_or_iid, field, initial_text, "MIID_")
        self._item_dirty = self._msg_dirty = True
        self._session_rev += 1
        return label

    def update_item_row(
        self,
        row_idx: int,
        updates: dict[str, Any],
        *,
        name_zh: str | None = None,
        help_zh: str | None = None,
    ) -> None:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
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
                self._item_dirty = True

        if name_zh is not None:
            n_lbl = str(row.values.get("名前", ""))
            if n_lbl:
                self.set_msg_text(n_lbl, name_zh)
        if help_zh is not None:
            h_lbl = str(row.values.get("ヘルプ", ""))
            if h_lbl:
                self.set_msg_text(h_lbl, help_zh)
        self._session_rev += 1

    def clone_item_row(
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
            raise ValueError("新道具内部编号 (IID_*) 不能为空")
        tbl = self.items_table()
        if any(r.key == new_key for r in tbl.rows):
            raise ValueError(f"内部编号已存在: {new_key}")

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
        allocated_labels: list[str] = []
        must_exist_labels: list[str] = []
        for field_name, raw_label, req_zh, prefix in (
            ("名前", new_name_label, new_name_zh, "MIID_"),
            ("ヘルプ", new_help_label, new_help_zh, "MIID_H_"),
        ):
            req_label = (raw_label or "").strip()
            if not req_label:
                continue
            if self.item_msg_doc is None:
                raise ValueError("缺少 Item.msbt.zst 文本包，无法绑定或创建独立文本键")
            src_lbl = str(src.values.get(field_name, "") or "")
            if req_zh is None:
                if req_label in self.item_msg_doc.labels:
                    cloned.values[field_name] = req_label
                    must_exist_labels.append(req_label)
                    continue
                if src_lbl and src_lbl in self.item_msg_doc.labels:
                    resolved = allocate_unique_msbt_label(
                        req_label,
                        tbl.rows,
                        self.item_msg_doc,
                        prefix=prefix,
                        extra_occupied=allocated_labels,
                    )
                    cloned.values[field_name] = resolved
                    allocated_labels.append(resolved)
                    must_exist_labels.append(resolved)
                    if trial_doc is None:
                        trial_doc = _clone_msbt_doc(self.item_msg_doc)
                    trial_doc._set_blob(resolved, self.item_msg_doc.txt_entries[self.item_msg_doc.labels[src_lbl]])
                    doc_changed = True
                    continue
                raise ValueError(f"无法创建文本键 {req_label}：未提供文本且源文本键不存在")

            resolved = allocate_unique_msbt_label(
                req_label,
                tbl.rows,
                self.item_msg_doc,
                prefix=prefix,
                extra_occupied=allocated_labels,
            )
            cloned.values[field_name] = resolved
            allocated_labels.append(resolved)
            must_exist_labels.append(resolved)
            if trial_doc is None:
                trial_doc = _clone_msbt_doc(self.item_msg_doc)
            if (src_lbl and src_lbl in self.item_msg_doc.labels
                    and req_zh == self.msg_text(src_lbl)):
                trial_doc._set_blob(resolved, self.item_msg_doc.txt_entries[self.item_msg_doc.labels[src_lbl]])
                doc_changed = True
            elif self._update_doc_msg_text(trial_doc, self._van_item_arg_labels, resolved, req_zh):
                doc_changed = True

        target_doc = trial_doc if trial_doc is not None else self.item_msg_doc
        for lbl in must_exist_labels:
            if target_doc is None or lbl not in target_doc.labels:
                raise ValueError(f"新绑定的 MSBT 文本键不存在：{lbl}")
        if doc_changed and trial_doc is not None:
            trial_doc.to_bytes()

        if doc_changed and trial_doc is not None and self.item_msg_doc is not None:
            vars(self.item_msg_doc).update(vars(trial_doc))
            self._msg_dirty = True

        tbl.rows.append(cloned)
        if hasattr(self, "_rows") and isinstance(self._rows, dict):
            self._rows[new_key] = cloned
        self._deleted_item_ids.discard(new_key)
        self._removed_item_rows.pop(new_key, None)
        self._item_dirty = True
        self._session_rev += 1
        return len(tbl.rows) - 1

    def revert_item_row(self, row_idx: int, *, to_vanilla: bool = False) -> bool:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        src_map = self._van_item_map if to_vanilla else self._base_item_map
        ent = src_map.get(row.key)
        if ent is None:
            return False
        row.values = copy.deepcopy(ent[1].values)
        self._deleted_item_ids.discard(row.key)
        self._item_dirty = True
        self._session_rev += 1
        return True

    def restore_deleted_item(self, iid: str) -> None:
        if self.find_item_row(iid) or iid not in self._removed_item_rows:
            raise ValueError("没有可恢复的已删除道具")
        rows = self.items_table().rows
        row = self._removed_item_rows.pop(iid)
        rows.insert(row.idx, row)
        for i, current in enumerate(rows):
            current.idx = i
        self._deleted_item_ids.discard(iid)
        self._item_dirty = True
        self._session_rev += 1

    def delete_added_item_row(self, row_idx: int, *, ref_snapshot=None, allow_readonly_refs=False) -> bool:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        if row.key in self._van_item_map:
            raise ValueError("不能删除原版 Item.bin 固有条目（会破坏原生行索引）")
        # Keep vanilla prefix intact
        van_tbl = self.van_bf.table("アイテム")
        if van_tbl and row_idx < len(van_tbl.rows):
            raise ValueError("不能删除原版行位置内的条目")
        if ref_snapshot is not None:
            from mod_ref_guard import check_delete_dependencies
            check_delete_dependencies(ref_snapshot, row.key).require_allowed(allow_readonly_refs)
        self._removed_item_rows[row.key] = row
        self._deleted_item_ids.add(row.key)
        tbl.rows.pop(row_idx)
        for i in range(row_idx, len(tbl.rows)):
            tbl.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1
        return True
