"""map_config.py - Stage, enemy strength/inventory/drop, and map chest editor engine."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any

import fefw_core as core
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import msbt

HERE = Path(__file__).resolve().parent

STAT_FIELDS = [
    ("HP", "HP"),
    ("力", "力量"),
    ("魔力", "魔力"),
    ("技", "技巧"),
    ("速さ", "速度"),
    ("幸運", "幸运"),
    ("守備", "防守"),
    ("魔防", "魔防"),
    ("魅力", "魅力"),
]

DIFF_GROUPS = [
    ("", "基础属性"),
    ("#2", "普通差分"),
    ("#3", "困难差分"),
    ("#4", "超难差分"),
    ("#5", "成长率"),
]

CHEST_TIDS = ("TID_宝箱_上", "TID_宝箱_下", "TID_宝箱_左", "TID_宝箱_右")
ITEM_SLOTS = [(f"アイテム{chr(0xff10 + k)}", f"落下{chr(0xff10 + k)}") for k in range(1, 6)]
ARMY_LABELS = {0: "我方", 1: "敌方", 3: "友军/中立"}


def _table_has_duplicate_groups(tbl: gb.Table | None) -> bool:
    return tbl is not None and tbl.kind == 2 and len({g.name for g in tbl.groups}) != len(tbl.groups)


def _bin_has_duplicate_groups(bf: gb.BinFile | None) -> bool:
    return bf is not None and any(_table_has_duplicate_groups(t) for t in bf.tables)


def _rows_equal_strict(ra: gb.Row, rb: gb.Row) -> bool:
    if ra.key != rb.key or ra.idx != rb.idx or ra.excel_row != rb.excel_row:
        return False
    all_keys = set(ra.values) | set(rb.values)
    return all(gb._norm_val(ra.values.get(k)) == gb._norm_val(rb.values.get(k)) for k in all_keys)


def _groups_differ_positional(ga_list: list[gb.Group], gb_list: list[gb.Group]) -> bool:
    if len(ga_list) != len(gb_list):
        return True
    for ga, gb_grp in zip(ga_list, gb_list):
        if (
            ga.name != gb_grp.name
            or ga.idx != gb_grp.idx
            or ga.excel_row != gb_grp.excel_row
            or ga.sub_flag != gb_grp.sub_flag
            or ga.extra_q3 != gb_grp.extra_q3
        ):
            return True
        if len(ga.rows) != len(gb_grp.rows):
            return True
        if any(not _rows_equal_strict(ra, rb) for ra, rb in zip(ga.rows, gb_grp.rows)):
            return True
    return False


def _bins_differ_safe(a: gb.BinFile | None, b: gb.BinFile | None) -> bool:
    """Duplicate-group-safe semantic comparison; uses gb.diff_bins fast path when group names are unique."""
    if a is None or b is None:
        return a is not b
    if not _bin_has_duplicate_groups(a) and not _bin_has_duplicate_groups(b):
        return bool(gb.diff_bins(a, b).get("tables"))
    a_tables = {t.name: t for t in a.tables}
    b_tables = {t.name: t for t in b.tables}
    if set(a_tables) != set(b_tables):
        return True
    for tname, ta in a_tables.items():
        tb = b_tables[tname]
        if ta.kind != tb.kind:
            return True
        if ta.kind == 1:
            if gb._diff_row_list(ta.rows, tb.rows):
                return True
        elif _table_has_duplicate_groups(ta) or _table_has_duplicate_groups(tb):
            if _groups_differ_positional(ta.groups, tb.groups):
                return True
        else:
            a_grps = {g.name: g for g in ta.groups}
            b_grps = {g.name: g for g in tb.groups}
            if set(a_grps) != set(b_grps):
                return True
            for gname, ga in a_grps.items():
                if gb._diff_row_list(ga.rows, b_grps[gname].rows):
                    return True
    return False

ITEM_KIND_LABELS = {
    0: "剑",
    1: "枪",
    2: "斧",
    3: "弓",
    4: "拳套",
    5: "黑魔法",
    6: "白魔法",
    7: "魔物/特殊",
    13: "盾牌/饰品",
}


def item_filter_group(kind: int, usage: int) -> tuple[str, str]:
    """Return (filter_category, display_label) for an Item.bin entry."""
    if kind in ITEM_KIND_LABELS:
        lbl = ITEM_KIND_LABELS[kind]
        return lbl, lbl
    if kind == 14:
        if usage in (2, 3, 5, 12, 14, 15, 16, 17, 18, 22):
            return "消耗品/钥匙/金块", "消耗/掉落"
        if usage == 13:
            return "炼成材料", "材料"
        return "食材/礼物/任务", "礼物/杂物"
    return "其他", "其他"


@dataclass
class StageInfo:
    stage_id: str
    title: str
    dispos_name: str
    terrain_name: str
    submap_name: str
    rel_level: int
    abs_level: int


class GameCatalog:
    """Localized lookup tables for persons, items, jobs, skills, and stage titles."""

    def __init__(
        self,
        vanilla_root: Path,
        mod_data_root: Path | None = None,
        *,
        job_session: Any | None = None,
    ):
        self.vanilla_root = vanilla_root
        self.van_gd = mp._find_vanilla_gamedata(vanilla_root)
        self.mod_data_root = mod_data_root
        self._job_session: Any | None = job_session
        cn_path = HERE / "chinese_names.json"
        self._cn: dict[str, dict[str, str]] = (
            json.loads(cn_path.read_text(encoding="utf-8")) if cn_path.is_file() else {}
        )
        self._item_ids = self._load_json(HERE / "item_ids.json")
        self._job_ids = self._load_json(HERE / "job_ids.json")
        self._skill_ids = self._load_json(HERE / "skill_ids.json")

        self._battle_titles = self._load_msbt("BattleTitle.msbt.zst")
        self._person_msgs = self._load_msbt("Person.msbt.zst")
        self._item_msgs = self._load_msbt("Item.msbt.zst")
        self._skill_msgs = self._load_msbt("Skill.msbt.zst")
        self._job_msgs: dict[str, str] = {}
        self._van_ride_msgs: dict[str, str] = {}
        self._mod_ride_msgs: dict[str, str] = {}
        self._ride_details_by_key: dict[str, dict[str, Any]] = msb.load_ride_details_catalog(
            HERE / "ride_details.json"
        )
        self._terrain_msgs = self._load_msbt("Terrain.msbt.zst")

        self.person_names: dict[str, str] = {}
        self.all_items: list[tuple[str, str]] = []   # [(iid, display)]
        self.item_entries: list[tuple[str, str, str, str]] = []  # [(iid, display, filter_group, kind_label)]
        self.all_skills: list[tuple[str, str]] = []  # [(sid, display)]
        self.all_jobs: list[tuple[str, str]] = []    # [(jid, display)]
        self._job_name_map: dict[str, str] = {}
        self._ride_name_map: dict[str, str] = {}
        self.terrain_styles: dict[str, tuple[tuple[int, int, int], str, int]] = {}
        self._build_catalogs()

    def attach_job_session(self, job_session: Any | None) -> None:
        self._job_session = job_session
        self.refresh_job_catalog()

    @staticmethod
    def _load_json(path: Path) -> dict[str, dict]:
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _load_msbt(self, name: str, *, prefer_mod: bool = False) -> dict[str, str]:
        base: dict[str, str] = {}
        msg_dir = mp._find_vanilla_msg_dir(self.vanilla_root, "CNzh")
        if msg_dir and (msg_dir / name).is_file():
            base = msbt.read(str(msg_dir / name))
        else:
            fallback = HERE / "CNzh" / name
            if fallback.is_file():
                base = msbt.read(str(fallback))
        if prefer_mod and self.mod_data_root is not None:
            mod_msg = msb.find_msg_file(self.mod_data_root, name)
            if mod_msg is not None and mod_msg.is_file():
                merged = dict(base)
                merged.update(msbt.read(str(mod_msg)))
                return merged
        return base

    def _load_mod_msbt_only(self, name: str) -> dict[str, str]:
        if self.mod_data_root is None:
            return {}
        mod_msg = msb.find_msg_file(self.mod_data_root, name)
        if mod_msg is not None and mod_msg.is_file():
            return msbt.read(str(mod_msg))
        return {}

    def _build_catalogs(self) -> None:
        item_bin = self.van_gd / "Item.bin"
        if item_bin.is_file():
            tbl = gb.read_bin(item_bin).table("アイテム")
            if tbl:
                for r in tbl.rows:
                    if not r.key or r.key.startswith(">") or r.key == "IID_無し":
                        continue
                    zh = self.item_name(r.key, r.values.get("名前", ""))
                    fg, kl = item_filter_group(int(r.values.get("種類", 15)), int(r.values.get("用途", 0)))
                    self.all_items.append((r.key, zh))
                    self.item_entries.append((r.key, zh, fg, kl))

        skill_bin = self.van_gd / "Skill.bin"
        if skill_bin.is_file():
            tbl = gb.read_bin(skill_bin).table("スキル")
            if tbl:
                for r in tbl.rows:
                    if not r.key or r.key.startswith("SID_>"):
                        continue
                    zh = self.skill_name(r.key, r.values.get("名前", ""))
                    self.all_skills.append((r.key, zh))

        self.refresh_job_catalog()

        person_bin = self.van_gd / "Person.bin"
        if person_bin.is_file():
            tbl = gb.read_bin(person_bin).table("個人")
            if tbl:
                for r in tbl.rows:
                    if r.key:
                        self.person_names[r.key] = self.person_name(r.key, r.values.get("名前", ""))

        terrain_bin = self.van_gd / "Terrain.bin"
        if terrain_bin.is_file():
            tbl = gb.read_bin(terrain_bin).table("地形属性")
            if tbl:
                for r in tbl.rows:
                    if not r.key:
                        continue
                    rgb = (int(r.values.get("R", 0)), int(r.values.get("G", 0)), int(r.values.get("B", 0)))
                    nkey = r.values.get("名前", "")
                    zh = self._terrain_msgs.get(nkey, "") or r.key.removeprefix("TID_")
                    kind = int(r.values.get("種類", 0))
                    self.terrain_styles[r.key] = (rgb, zh, kind)

    def terrain_info(self, tid: str) -> tuple[tuple[int, int, int], str, int]:
        if tid in self.terrain_styles:
            return self.terrain_styles[tid]
        if not tid:
            return (42, 46, 56), "空", 0
        return (160, 160, 160), tid.removeprefix("TID_"), 0

    def _cn_lookup(self, cat: str, key: str) -> str:
        if not key:
            return ""
        h = f"{core.id_hash(key):08x}"
        return self._cn.get(cat, {}).get(h, "")

    def person_name(self, pid: str, name_key: str = "") -> str:
        if pid in self.person_names:
            return self.person_names[pid]
        zh = self._cn_lookup("units", pid)
        if not zh and name_key:
            zh = self._person_msgs.get(name_key, "")
        if not zh:
            zh = pid.removeprefix("PID_")
        return zh

    def item_name(self, iid: str, name_key: str = "") -> str:
        if not iid:
            return ""
        zh = self._cn_lookup("items", iid)
        if not zh and name_key:
            zh = self._item_msgs.get(name_key, "")
        if not zh:
            h = f"{core.id_hash(iid):08x}"
            meta = self._item_ids.get(h, {})
            zh = meta.get("en") or meta.get("jp") or iid.removeprefix("IID_")
        return zh

    def skill_name(self, sid: str, name_key: str = "") -> str:
        if not sid:
            return ""
        zh = self._cn_lookup("skills", sid)
        if not zh and name_key:
            zh = self._skill_msgs.get(name_key, "")
        if not zh:
            zh = sid.removeprefix("SID_")
        return zh

    def refresh_job_catalog(self) -> None:
        """Rebuild job & ride lookup tables from live `JobConfigSession` or Mod-priority `Job.bin`."""
        self.all_jobs = []
        self._job_name_map = {}
        self._ride_name_map = {}
        if self._job_session is not None:
            js = self._job_session
            cur_msgs = js._cur_msg_texts()
            for jid in js.all_job_ids():
                zh = str(js.job_name(jid, _cur_msgs=cur_msgs) or "")
                self._job_name_map[jid] = zh
                self.all_jobs.append((jid, zh))
            for rid in js.all_ride_ids():
                self._ride_name_map[rid] = str(js.ride_name(rid, _cur_msgs=cur_msgs) or "")
            return

        self._job_msgs = self._load_msbt("Job.msbt.zst", prefer_mod=True)
        self._van_ride_msgs = self._load_msbt("Ride.msbt.zst", prefer_mod=False)
        self._mod_ride_msgs = self._load_mod_msbt_only("Ride.msbt.zst")
        mod_job = (self.mod_data_root / "GameData" / "Job.bin") if self.mod_data_root else None
        job_bin = mod_job if (mod_job is not None and mod_job.is_file()) else (self.van_gd / "Job.bin")
        if job_bin.is_file():
            bf = gb.read_bin(job_bin)
            tbl = bf.table("兵種")
            if tbl:
                for r in tbl.rows:
                    if not r.key:
                        continue
                    nkey = str(r.values.get("名前", "") or "")
                    zh = (self._job_msgs.get(nkey, "") if nkey else "") or self._cn_lookup("classes", r.key)
                    if not zh:
                        h = f"{core.id_hash(r.key):08x}"
                        meta = self._job_ids.get(h, {})
                        zh = meta.get("en") or meta.get("jp") or r.key.removeprefix("JID_")
                    self._job_name_map[r.key] = zh
                    self.all_jobs.append((r.key, zh))
            rt = bf.table("乗り物")
            if rt:
                for r in rt.rows:
                    if not r.key:
                        continue
                    nkey = str(r.values.get("名前", "") or "")
                    self._ride_name_map[r.key] = msb.resolve_ride_name(
                        r.key,
                        nkey,
                        mod_ride_msgs=self._mod_ride_msgs,
                        van_ride_msgs=self._van_ride_msgs,
                        ride_details_by_key=self._ride_details_by_key,
                    )

    def job_name(self, jid: str) -> str:
        if not jid:
            return ""
        if self._job_session is not None:
            if self._job_session.find_job_row(jid) is not None:
                return str(self._job_session.job_name(jid))
        if jid in self._job_name_map:
            return self._job_name_map[jid]
        zh = self._cn_lookup("classes", jid)
        if not zh:
            h = f"{core.id_hash(jid):08x}"
            meta = self._job_ids.get(h, {})
            zh = meta.get("en") or meta.get("jp") or jid.removeprefix("JID_")
        return zh

    def ride_name(self, rid: str) -> str:
        if not rid:
            return ""
        if self._job_session is not None:
            if self._job_session.find_ride_row(rid) is not None:
                return str(self._job_session.ride_name(rid))
        if rid in self._ride_name_map:
            return self._ride_name_map[rid]
        return msb.resolve_ride_name(
            rid,
            "",
            mod_ride_msgs=self._mod_ride_msgs,
            van_ride_msgs=self._van_ride_msgs,
            ride_details_by_key=self._ride_details_by_key,
        )

    def battle_title(self, title_key: str, fallback: str) -> str:
        return self._battle_titles.get(title_key, "") or fallback


class MapConfigSession:
    """In-memory map configuration editor with undo-free patch diff & romfs export."""

    def __init__(
        self,
        vanilla_root: Path,
        existing_mod_root: Path | None = None,
        *,
        job_session: Any | None = None,
    ):
        self.vanilla_root = vanilla_root
        self.van_gd = mp._find_vanilla_gamedata(vanilla_root)
        self.mod_romfs = mp._resolve_romfs_root(existing_mod_root) if existing_mod_root else None
        self.catalog = GameCatalog(vanilla_root, self.mod_romfs, job_session=job_session)

        self._van_bins: dict[str, gb.BinFile] = {}
        self._base_bins: dict[str, gb.BinFile] = {}
        self._cur_bins: dict[str, gb.BinFile] = {}
        self._dirty_bins: set[str] = set()

        self._van_terrains: dict[str, dict[str, Any]] = {}
        self._base_terrains: dict[str, dict[str, Any]] = {}
        self._cur_terrains: dict[str, dict[str, Any]] = {}
        self._dirty_terrains: set[str] = set()

        self._stages: list[StageInfo] | None = None
        self._edit_seq = 0
        self._bin_revs: dict[str, int] = {}
        self._exported_project_snapshots: dict[tuple[int, int], dict[str, gb.BinFile]] = {}
        self._export_lock = threading.Lock()

    def attach_job_session(self, job_session: Any | None) -> None:
        self.catalog.attach_job_session(job_session)

    def refresh_job_catalog(self) -> None:
        self.catalog.refresh_job_catalog()

    def _load_bin(self, rel: str) -> gb.BinFile:
        if rel not in self._cur_bins:
            van_p = self.van_gd / rel
            vbf = gb.read_bin(van_p)
            self._van_bins[rel] = vbf
            mod_p = (self.mod_romfs / "GameData" / rel) if self.mod_romfs else None
            if mod_p and mod_p.is_file():
                bbf = gb.read_bin(mod_p)
                self._base_bins[rel] = bbf
                self._cur_bins[rel] = copy.deepcopy(bbf)
            else:
                self._base_bins[rel] = copy.deepcopy(vbf)
                self._cur_bins[rel] = copy.deepcopy(vbf)
        return self._cur_bins[rel]

    def _load_terrain(self, terrain_name: str) -> dict[str, Any] | None:
        fname = f"{terrain_name}.txt"
        if fname not in self._cur_terrains:
            van_p = self.van_gd / "Terrains" / fname
            if not van_p.is_file():
                return None
            vobj = json.loads(van_p.read_text(encoding="utf-8"))
            self._van_terrains[fname] = vobj
            mod_p = (self.mod_romfs / "GameData" / "Terrains" / fname) if self.mod_romfs else None
            if mod_p and mod_p.is_file():
                mobj = json.loads(mod_p.read_text(encoding="utf-8"))
                self._base_terrains[fname] = copy.deepcopy(mobj)
                self._cur_terrains[fname] = mobj
            else:
                self._base_terrains[fname] = copy.deepcopy(vobj)
                self._cur_terrains[fname] = copy.deepcopy(vobj)
        return self._cur_terrains[fname]

    def mark_bin_dirty(self, rel: str) -> None:
        self._dirty_bins.add(rel)
        self._bin_revs[rel] = self._bin_revs.get(rel, 0) + 1
        self._edit_seq += 1

    def _sync_bin_dirty(self, rel: str) -> None:
        cur = self._cur_bins.get(rel)
        base = self._base_bins.get(rel)
        if cur is not None and base is not None and not _bins_differ_safe(base, cur):
            self._dirty_bins.discard(rel)
        else:
            self._dirty_bins.add(rel)
        self._bin_revs[rel] = self._bin_revs.get(rel, 0) + 1
        self._edit_seq += 1

    def mark_terrain_dirty(self, terrain_name: str) -> None:
        fname = f"{terrain_name}.txt"
        cur = self._cur_terrains.get(fname)
        base = self._base_terrains.get(fname)
        if cur is not None and base is not None and cur == base:
            self._dirty_terrains.discard(fname)
        else:
            self._dirty_terrains.add(fname)
        self._edit_seq += 1

    def reconcile_dirty_flags(self) -> None:
        """Drop dirty markers whose current data matches the loaded Mod/vanilla baseline."""
        for rel in list(self._dirty_bins):
            cur = self._cur_bins.get(rel)
            base = self._base_bins.get(rel)
            if cur is not None and base is not None and not _bins_differ_safe(base, cur):
                self._dirty_bins.discard(rel)
                self._bin_revs[rel] = self._bin_revs.get(rel, 0) + 1
        for fname in list(self._dirty_terrains):
            cur = self._cur_terrains.get(fname)
            base = self._base_terrains.get(fname)
            if cur is not None and base is not None and cur == base:
                self._dirty_terrains.discard(fname)

    def dirty_summary(self) -> tuple[int, int]:
        return len(self._dirty_bins), len(self._dirty_terrains)

    def has_unsaved_changes(self) -> bool:
        return bool(self._dirty_bins or self._dirty_terrains)

    def unsaved_summary(self) -> list[str]:
        items = sorted(self._dirty_bins)
        items.extend(f"Terrains/{fname}" for fname in sorted(self._dirty_terrains))
        return items

    # ------------------------------------------------------------------ stages
    def stages(self) -> list[StageInfo]:
        if self._stages is not None:
            return self._stages
        bf = self._load_bin("BattleField.bin")
        tbl = bf.table("戦場")
        out: list[StageInfo] = []
        if tbl:
            for r in tbl.rows:
                disp = r.values.get("配置名", "")
                if not disp or not (self.van_gd / "Dispos" / f"{disp}.bin").is_file():
                    continue
                out.append(StageInfo(
                    stage_id=r.key,
                    title=self.catalog.battle_title(r.values.get("タイトル名", ""), r.key),
                    dispos_name=disp,
                    terrain_name=r.values.get("地形名", ""),
                    submap_name=r.values.get("派生地形", ""),
                    rel_level=int(r.values.get("相対#2", 0)),
                    abs_level=int(r.values.get("絶対", 0)),
                ))
        self._stages = out
        return out

    def stage_by_id(self, stage_id: str) -> StageInfo | None:
        for s in self.stages():
            if s.stage_id == stage_id:
                return s
        return None

    def battlefield_row(self, stage_id: str) -> gb.Row | None:
        bf = self._load_bin("BattleField.bin")
        tbl = bf.table("戦場")
        if not tbl:
            return None
        return next((r for r in tbl.rows if r.key == stage_id), None)

    def set_stage_levels(self, stage: StageInfo, rel_level: int, abs_level: int) -> None:
        rel_v = int(rel_level)
        abs_v = int(abs_level)
        if not (-128 <= rel_v <= 127):
            raise ValueError(f"关卡 {stage.stage_id} 的相对等级 (相対#2, s8) 超出范围 [-128, 127]：{rel_v}")
        if not (0 <= abs_v <= 255):
            raise ValueError(f"关卡 {stage.stage_id} 的绝对等级 (絶対, u8) 超出范围 [0, 255]：{abs_v}")
        row = self.battlefield_row(stage.stage_id)
        if row is None:
            return
        row.values["相対#2"] = rel_v
        row.values["絶対"] = abs_v
        stage.rel_level = rel_v
        stage.abs_level = abs_v
        self._sync_bin_dirty("BattleField.bin")

    # ------------------------------------------------------------------ Dispos & Person
    def dispos_groups(self, stage: StageInfo) -> list[gb.Group]:
        rel = f"Dispos/{stage.dispos_name}.bin"
        bf = self._load_bin(rel)
        tbl = bf.table("配置")
        return list(tbl.groups) if tbl else []

    def stage_enemy_count(self, stage: StageInfo) -> int:
        return sum(
            1 for g in self.dispos_groups(stage) for r in g.rows if r.values.get("軍") == 1
        )

    def person_row(self, pid: str) -> gb.Row | None:
        if not pid:
            return None
        bf = self._load_bin("Person.bin")
        tbl = bf.table("個人")
        if not tbl:
            return None
        return next((r for r in tbl.rows if r.key == pid), None)

    # ------------------------------------------------------------------ Chests (Terrains)
    def _ensure_submap(self, stage: StageInfo) -> tuple[dict[str, Any], dict[str, Any]] | tuple[None, None]:
        terr = self._load_terrain(stage.terrain_name)
        if terr is None:
            return None, None
        submaps = terr.setdefault("submaps", [])
        sm = next((s for s in submaps if s.get("name") == stage.submap_name), None)
        if sm is None and stage.submap_name:
            sm = {
                "name": stage.submap_name,
                "offsetX": 0,
                "offsetZ": 0,
                "sizeX": int(terr.get("width", 0)),
                "sizeZ": int(terr.get("height", 0)),
                "unders": [],
                "uppers": [],
            }
            submaps.append(sm)
        return terr, sm

    def stage_chests(self, stage: StageInfo) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (submap_chests, base_chests). Each entry has tid, x, z."""
        terr = self._load_terrain(stage.terrain_name)
        if terr is None:
            return [], []
        w = int(terr.get("width", 0))
        h = int(terr.get("height", 0))
        raw_unders = terr.get("unders", [])
        stride = 32 if len(raw_unders) == 1024 else w
        base_chests = []
        if stride > 0:
            for idx, tid in enumerate(raw_unders):
                if "宝箱" in tid:
                    cx, cz = idx % stride, idx // stride
                    if 0 <= cx < w and 0 <= cz < h:
                        base_chests.append({"tid": tid, "x": cx, "z": cz})
        sm = next((s for s in terr.get("submaps", []) if s.get("name") == stage.submap_name), None)
        sub_chests = []
        if sm is not None:
            for u_idx, u in enumerate(sm.get("unders", [])):
                if "宝箱" in u.get("tid", ""):
                    sub_chests.append({"tid": u["tid"], "x": int(u["x"]), "z": int(u["z"]), "under_index": u_idx})
        return sub_chests, base_chests

    def stage_terrain_grid(self, stage: StageInfo) -> dict[str, Any] | None:
        """Build resolved 2D terrain grid (base + submap unders/uppers) for visualization."""
        terr = self._load_terrain(stage.terrain_name)
        if terr is None:
            return None
        w = int(terr.get("width", 0))
        h = int(terr.get("height", 0))
        raw_unders = terr.get("unders", [])
        stride = 32 if len(raw_unders) == 1024 else w
        grid: list[list[str]] = []
        for z in range(h):
            row: list[str] = []
            for x in range(w):
                idx = z * stride + x
                tid = raw_unders[idx] if 0 <= idx < len(raw_unders) else ""
                row.append(tid)
            grid.append(row)

        uppers: dict[tuple[int, int], str] = {}
        raw_uppers = terr.get("uppers", [])
        for idx, tid in enumerate(raw_uppers):
            if tid:
                ux, uz = idx % stride, idx // stride
                if 0 <= ux < w and 0 <= uz < h:
                    uppers[(ux, uz)] = tid

        sm = next((s for s in terr.get("submaps", []) if s.get("name") == stage.submap_name), None)
        submap_bounds = None
        if sm is not None:
            submap_bounds = (
                int(sm.get("offsetX", 0)),
                int(sm.get("offsetZ", 0)),
                int(sm.get("sizeX", w)),
                int(sm.get("sizeZ", h)),
            )
            for u in sm.get("unders", []):
                ux, uz, tid = int(u.get("x", -1)), int(u.get("z", -1)), u.get("tid", "")
                if 0 <= ux < w and 0 <= uz < h and tid:
                    grid[uz][ux] = tid
            for u in sm.get("uppers", []):
                ux, uz, tid = int(u.get("x", -1)), int(u.get("z", -1)), u.get("tid", "")
                if 0 <= ux < w and 0 <= uz < h and tid:
                    uppers[(ux, uz)] = tid

        return {
            "width": w,
            "height": h,
            "submap": submap_bounds,
            "unders": grid,
            "uppers": uppers,
        }

    def add_chest(self, stage: StageInfo, x: int, z: int, tid: str = "TID_宝箱_下") -> None:
        if tid not in CHEST_TIDS:
            raise ValueError(f"Unsupported chest TID: {tid}")
        terr, sm = self._ensure_submap(stage)
        if terr is None or sm is None:
            raise ValueError(f"Missing terrain/submap for {stage.stage_id}")
        w = int(terr.get("width", 0))
        h = int(terr.get("height", 0))
        if not (0 <= x < w and 0 <= z < h):
            raise ValueError(f"Chest coordinates ({x}, {z}) out of bounds ({w}x{h})")
        sm.setdefault("unders", []).append({"tid": tid, "x": int(x), "z": int(z)})
        self.mark_terrain_dirty(stage.terrain_name)

    def update_chest(self, stage: StageInfo, under_index: int, x: int, z: int, tid: str) -> None:
        if tid not in CHEST_TIDS:
            raise ValueError(f"Unsupported chest TID: {tid}")
        terr, sm = self._ensure_submap(stage)
        if terr is None or sm is None:
            raise ValueError(f"Missing terrain/submap for {stage.stage_id}")
        w = int(terr.get("width", 0))
        h = int(terr.get("height", 0))
        if not (0 <= x < w and 0 <= z < h):
            raise ValueError(f"Chest coordinates ({x}, {z}) out of bounds ({w}x{h})")
        unders = sm.get("unders", [])
        if not (0 <= under_index < len(unders)):
            raise IndexError("Chest index out of range")
        unders[under_index] = {"tid": tid, "x": int(x), "z": int(z)}
        self.mark_terrain_dirty(stage.terrain_name)

    def remove_chest(self, stage: StageInfo, under_index: int) -> None:
        _, sm = self._ensure_submap(stage)
        if sm is None:
            return
        unders = sm.get("unders", [])
        if 0 <= under_index < len(unders):
            unders.pop(under_index)
            self.mark_terrain_dirty(stage.terrain_name)

    # ------------------------------------------------------------------ Batch Presets
    def apply_preset(
        self,
        stage_ids: list[str] | None,
        *,
        level_delta: int = 0,
        stat_add: int = 0,
        stat_scale: float = 1.0,
        drop_mode: str = "none",      # "none" | "first" | "all"
        add_drop_item: str = "",
    ) -> dict[str, int]:
        """Apply batch enemy strength & drop adjustments to selected (or all) stages."""
        targets = (
            [self.stage_by_id(sid) for sid in stage_ids]
            if stage_ids is not None else self.stages()
        )
        targets = [s for s in targets if s is not None]
        scaled_pids: set[str] = set()
        stats_report = {"stages": len(targets), "enemies": 0, "persons_tuned": 0, "drops_set": 0}

        for st in targets:
            rel = f"Dispos/{st.dispos_name}.bin"
            dispos_dirty = False
            if level_delta != 0:
                bf_row = self.battlefield_row(st.stage_id)
                if bf_row is not None:
                    if st.abs_level > 0:
                        self.set_stage_levels(st, st.rel_level, max(1, st.abs_level + level_delta))
                    else:
                        self.set_stage_levels(st, max(-99, min(99, st.rel_level + level_delta)), st.abs_level)

            for grp in self.dispos_groups(st):
                for row in grp.rows:
                    if row.values.get("軍") != 1:
                        continue
                    stats_report["enemies"] += 1
                    if level_delta != 0 and int(row.values.get("レベル", 0)) > 0:
                        row.values["レベル"] = max(1, min(99, int(row.values["レベル"]) + level_delta))
                        dispos_dirty = True

                    if drop_mode in ("first", "all"):
                        for idx, (ik, dk) in enumerate(ITEM_SLOTS):
                            if row.values.get(ik):
                                if drop_mode == "all" or idx == 0:
                                    if row.values.get(dk, 0) == 0:
                                        row.values[dk] = 1
                                        stats_report["drops_set"] += 1
                                        dispos_dirty = True

                    if add_drop_item:
                        already_drops = any(
                            row.values.get(ik) and row.values.get(dk, 0) != 0
                            for ik, dk in ITEM_SLOTS
                        )
                        if not already_drops:
                            for ik, dk in ITEM_SLOTS:
                                if not row.values.get(ik):
                                    row.values[ik] = add_drop_item
                                    row.values[dk] = 1
                                    stats_report["drops_set"] += 1
                                    dispos_dirty = True
                                    break

                    pid = row.values.get("個人", "")
                    if pid and pid not in scaled_pids and (stat_add != 0 or abs(stat_scale - 1.0) > 1e-6):
                        prow = self.person_row(pid)
                        if prow is not None:
                            scaled_pids.add(pid)
                            for sk, _ in STAT_FIELDS:
                                base_v = int(prow.values.get(sk, 0))
                                new_base = int(round(base_v * stat_scale)) + stat_add
                                prow.values[sk] = max(-99, min(999, new_base))
                                for suf in ("#2", "#3", "#4"):
                                    dv = int(prow.values.get(sk + suf, 0))
                                    if dv != 0:
                                        prow.values[sk + suf] = max(-99, min(999, int(round(dv * stat_scale))))
                            stats_report["persons_tuned"] += 1
                            self.mark_bin_dirty("Person.bin")

            if dispos_dirty:
                self.mark_bin_dirty(rel)

        return stats_report

    # ------------------------------------------------------------------ Export
    def export_project(self, project_dir: Path, *, name: str | None = None) -> dict[str, Any]:
        """Write modified GameData/*.bin patches and Terrains/*.txt atomically via 3-way merge."""
        project_dir = Path(project_dir)
        project_dir.mkdir(parents=True, exist_ok=True)
        proj_fs_id = msb.dir_fs_id(project_dir)

        with self._export_lock, mp.project_export_lock(project_dir):
            manifest_path = project_dir / "mod.json"
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)

            snap = self._exported_project_snapshots.get(proj_fs_id, {})
            planned_writes: list[tuple[Path, bytes]] = []
            planned_unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}
            gd_patches = list(existing.get("gamedata_patches", []))
            terr_patches = list(existing.get("terrain_patches", []))

            loaded_mod_bins = {
                rel
                for rel in self._cur_bins
                if _bins_differ_safe(self._van_bins[rel], self._cur_bins[rel])
            }
            candidate_rels = sorted(set(self._dirty_bins) | set(snap.keys()) | loaded_mod_bins)
            for rel in candidate_rels:
                plan = msb.plan_three_way_bin_patch(
                    project_dir,
                    rel,
                    self._van_bins[rel],
                    self._base_bins[rel],
                    self._cur_bins[rel],
                    snap.get(rel),
                    validate_growth=True,
                )
                if plan is None:
                    continue
                expected_originals[plan["dest"]] = plan["disk_raw"]
                if plan["action"] == "write":
                    planned_writes.append((plan["dest"], plan["patch_bytes"]))
                    if rel not in gd_patches:
                        gd_patches.append(rel)
                else:
                    if plan["action"] == "unlink":
                        planned_unlinks.append(plan["dest"])
                    gd_patches = [p for p in gd_patches if p != rel]

            loaded_mod_terrains = {
                fname
                for fname, cur in self._cur_terrains.items()
                if cur != self._van_terrains.get(fname)
            }
            for fname in sorted(set(self._dirty_terrains) | loaded_mod_terrains):
                cur = self._cur_terrains[fname]
                if cur == self._van_terrains.get(fname):
                    continue
                out_t = project_dir / "patches" / "terrains" / f"{fname}.json"
                expected_originals[out_t] = out_t.read_bytes() if out_t.is_file() else None
                planned_writes.append((out_t, json.dumps(cur, ensure_ascii=False, indent=2).encode("utf-8")))
                if fname not in terr_patches:
                    terr_patches.append(fname)

            manifest = msb.build_updated_manifest(
                existing,
                name=name,
                default_name="custom-map-mod",
                gd_patches=gd_patches,
                msg_patches=existing.get("msg_patches", []),
                sort_patches=False,
            )
            manifest["terrain_patches"] = terr_patches
            planned_writes.append((manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))

            project_dir.mkdir(parents=True, exist_ok=True)
            mp.atomic_commit_files(planned_writes, planned_unlinks, expected_originals=expected_originals)

            new_snap = dict(snap)
            for rel in candidate_rels:
                new_snap[rel] = copy.deepcopy(self._cur_bins[rel])
            self._exported_project_snapshots[proj_fs_id] = new_snap
            return manifest

    def export_romfs(self, out_romfs_dir: Path, *, include_base_mod: bool = True) -> dict[str, int]:
        """Build modified .bin and Terrain files directly to a playable romfs/ directory."""
        out_romfs_dir.mkdir(parents=True, exist_ok=True)
        counts = {"gamedata": 0, "terrains": 0, "copied_mod_files": 0}

        if include_base_mod and self.mod_romfs and self.mod_romfs.is_dir():
            for src in sorted(self.mod_romfs.rglob("*")):
                if not src.is_file() or mp.is_macos_metadata(src.name):
                    continue
                rel = src.relative_to(self.mod_romfs)
                dest = out_romfs_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                counts["copied_mod_files"] += 1

        loaded_mod_bins = {
            rel
            for rel in self._cur_bins
            if _bins_differ_safe(self._van_bins[rel], self._cur_bins[rel])
        }
        for rel in sorted(set(self._dirty_bins) | loaded_mod_bins):
            vbf = self._van_bins[rel]
            cbf = self._cur_bins[rel]
            if not _bins_differ_safe(vbf, cbf):
                continue
            dest = out_romfs_dir / "GameData" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(gb.write_bin(cbf))
            counts["gamedata"] += 1

        loaded_mod_terrains = {
            fname
            for fname, cur in self._cur_terrains.items()
            if cur != self._van_terrains.get(fname)
        }
        for fname in sorted(set(self._dirty_terrains) | loaded_mod_terrains):
            cur = self._cur_terrains[fname]
            if cur == self._van_terrains.get(fname):
                continue
            dest = out_romfs_dir / "GameData" / "Terrains" / fname
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(cur, ensure_ascii=False, indent=4), encoding="utf-8")
            counts["terrains"] += 1

        return counts
