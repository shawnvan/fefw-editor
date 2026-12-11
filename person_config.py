"""person_config.py - Route B character mod session (Person / Growth / AssetTable / Profile / Reliance / Costume / Spine).

Supports:
- Reading/editing vanilla & modded Person.bin, Growth.bin, AssetTable.bin, Profile.bin,
  Reliance.bin, Costume.bin, and CNzh/{Person,Roster}.msbt.zst
- One-click Route B character cloning/creation with FNV-1 PID hash checks, safe
  `通し番号` slot allocation, Growth/Asset/Profile/Reliance scaffolding, and Spine
  `UI/Face/<Name>/` portrait staging
- Atomic save back to Mod directory (with G0TP/G0MP/resources.bin sync when applicable),
  structured mod_project export, full romfs/ export, and 3-way merge integration.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any

import g0_plan
import gamedata_bin as gb
import item_config as ic
import merge_adapters as ma
import mod_project as mp
import msbt

PERSON_FILTER_CATEGORIES: tuple[str, ...] = (
    "全部",
    "仅 Mod 新增/修改",
    "未保存修改",
    "有支援编号(自机)",
    "无编号(NPC/敌方)",
)

PERSON_STAT_KEYS: tuple[tuple[str, str], ...] = (
    ("HP", "HP"),
    ("力", "力量"),
    ("魔力", "魔力"),
    ("技", "技巧"),
    ("速さ", "速度"),
    ("幸運", "幸运"),
    ("守備", "防守"),
    ("魔防", "魔防"),
    ("魅力", "魅力"),
    ("視界", "视界"),
    ("移動", "移动"),
)

PERSON_GROWTH_KEYS: tuple[tuple[str, str], ...] = (
    ("HP#5", "HP成长%"),
    ("力#5", "力量成长%"),
    ("魔力#5", "魔力成长%"),
    ("技#5", "技巧成长%"),
    ("速さ#5", "速度成长%"),
    ("幸運#5", "幸运成长%"),
    ("守備#5", "防守成长%"),
    ("魔防#5", "魔防成长%"),
    ("魅力#5", "魅力成长%"),
)

PERSON_CAP_KEYS: tuple[tuple[str, str], ...] = (
    ("HP#6", "HP上限"),
    ("力#6", "力上限"),
    ("魔力#6", "魔力上限"),
    ("技#6", "技上限"),
    ("速さ#6", "速上限"),
    ("幸運#6", "幸上限"),
    ("守備#6", "防上限"),
    ("魔防#6", "魔防上限"),
    ("魅力#6", "魅上限"),
    ("視界#6", "视界上限"),
    ("移動#6", "移动上限"),
)

PERSON_APT_KEYS: tuple[tuple[str, str], ...] = (
    ("剣", "剑"),
    ("槍", "枪"),
    ("斧", "斧"),
    ("弓", "弓"),
    ("格闘", "格斗"),
    ("黒魔", "黑魔"),
    ("白魔", "白魔"),
    ("特殊", "特殊"),
    ("歩兵", "步兵"),
    ("騎馬", "骑马"),
    ("重装", "重装"),
    ("飛行", "飞行"),
    ("指揮", "指挥"),
)

PERSON_APT_MOD_KEYS: tuple[tuple[str, str], ...] = (
    ("剣#2", "剑补正"),
    ("槍#2", "枪补正"),
    ("斧#2", "斧补正"),
    ("弓#2", "弓补正"),
    ("格闘#2", "格斗补正"),
    ("黒魔#2", "黑魔补正"),
    ("白魔#2", "白魔补正"),
    ("特殊#2", "特殊补正"),
    ("歩兵#2", "步兵补正"),
    ("騎兵", "骑兵补正"),
    ("重装#2", "重装补正"),
    ("飛行#2", "飞行补正"),
    ("指揮#2", "指挥补正"),
)

GENDER_LABELS: dict[int, str] = {
    0: "0 - 未设定/无",
    1: "1 - 男",
    2: "2 - 女",
}

PROFICIENCY_TYPE_LABELS: dict[int, str] = {
    0: "0 - 等级/通用",
    1: "1 - 剑",
    2: "2 - 枪",
    3: "3 - 斧",
    4: "4 - 弓",
    5: "5 - 格斗",
    6: "6 - 黑魔",
    7: "7 - 白魔",
    8: "8 - 特殊",
    9: "9 - 步兵",
    10: "10 - 骑兵",
    11: "11 - 重装",
    12: "12 - 飞行",
    13: "13 - 指挥",
}

JOB_RANK_LABELS: dict[int, str] = {
    0: "0-特殊/无职",
    1: "1-初阶",
    2: "2-中阶",
    3: "3-高阶",
    4: "4-最上级",
    5: "5-专属",
}

GROWTH_LIST_LEVELS: tuple[str, ...] = tuple(str(i) for i in range(1, 80)) + ("80～",)

GROWTH_LIST_CATEGORY_LABELS: dict[int, str] = {
    0: "0 - 兵种晋升路线 (JID)",
    4: "4 - 自动武器 1 (IID)",
    5: "5 - 自动武器 2 (IID)",
    6: "6 - 自动武器 3 (IID)",
    7: "7 - 自动武器 4 (IID)",
    8: "8 - 自动道具/药水 (IID)",
    2: "2 - 坐骑阶段 (仅乗り物)",
    1: "1 - 预留槽位 1",
    3: "3 - 预留槽位 3",
    9: "9 - 预留槽位 9",
}

GROWTH_LIST_DEFAULT_CATS: tuple[int, ...] = (0, 1, 3, 4, 5, 6, 7, 8, 9)

AUTO_GROWTH_SKILL_BITS: tuple[tuple[int, str, str], ...] = (
    (0, "剣", "剑"),
    (1, "槍", "枪"),
    (2, "斧", "斧"),
    (3, "弓", "弓"),
    (4, "格闘", "格斗"),
    (5, "黒魔", "黑魔"),
    (6, "白魔", "白魔"),
    (7, "特殊", "特殊"),
    (8, "歩兵", "步兵"),
    (9, "騎馬", "骑马"),
    (10, "重装", "重装"),
    (11, "飛行", "飞行"),
    (12, "指揮", "指挥"),
)


def growth_level_sort_key(lvl_col: str) -> int:
    s = str(lvl_col).strip()
    if s == "80～":
        return 80
    return int(s) if s.isdigit() else 999


def jid_to_growth_token(jid: str) -> str:
    return jid.strip().removeprefix("JID_")


def growth_token_to_jid(tok: str) -> str:
    s = tok.strip()
    if not s:
        return ""
    return s if s.startswith("JID_") else f"JID_{s}"


def iid_to_growth_token(iid: str) -> str:
    s = iid.strip()
    if s == "なし":
        return "なし"
    return s.removeprefix("IID_")


def growth_token_to_iid(tok: str) -> str:
    s = tok.strip()
    if not s or s == "なし":
        return ""
    return s if s.startswith("IID_") else f"IID_{s}"


def format_rgba_hex(val: int) -> str:
    """Format a packed u32 color integer as `0xRRGGBBAA` (or `0x00000000`)."""
    return f"0x{(int(val) & 0xFFFFFFFF):08X}"


def parse_rgba_hex(text: str | int) -> int:
    """Parse hex/int color input into an unsigned 32-bit integer."""
    if isinstance(text, int):
        return text & 0xFFFFFFFF
    s = str(text).strip()
    if not s:
        return 0
    if s.startswith("#"):
        s = "0x" + s[1:]
    return int(s, 0) & 0xFFFFFFFF


@dataclass(frozen=True)
class PersonRowStatus:
    pid: str
    origin_status: str  # "vanilla" | "mod_modified" | "mod_added"
    unsaved: bool
    has_serial: bool
    serial: int


class PersonConfigSession:
    """Editable multi-file session for Route B character mods."""

    def __init__(
        self,
        vanilla_root: Path,
        mod_dir: Path | None = None,
        *,
        item_skill_session: ic.ItemConfigSession | None = None,
    ) -> None:
        self.vanilla_root = Path(vanilla_root)
        self.van_gd = mp._find_vanilla_gamedata(self.vanilla_root)
        self.van_root = self.van_gd.parent if self.van_gd.name == "GameData" else self.vanilla_root

        self.mod_data_root: Path | None = None
        self.mod_gd: Path | None = None
        if mod_dir is not None:
            self.mod_data_root = mp.resolve_mod_data_root(Path(mod_dir))
            self.mod_gd = mp.resolve_mod_gamedata_dir(Path(mod_dir))

        self._session_rev = 0
        self._edit_seq = 0
        self._exported_project_files: dict[str, dict[str, str | None]] = {}
        self._own_deleted_project_keys: dict[str, dict[str, str]] = {}
        self._exported_project_snapshots: dict[tuple[int, int], dict[str, Any]] = {}
        self._export_lock = threading.Lock()

        # Load core GameData bins (vanilla + active mod overlay if present)
        self._bin_specs: dict[str, str] = {
            "person": "Person.bin",
            "growth": "Growth.bin",
            "asset": "AssetTable.bin",
            "profile": "Profile.bin",
            "reliance": "Reliance.bin",
            "costume": "Costume.bin",
        }
        self.van_bins: dict[str, gb.BinFile] = {}
        self.base_bins: dict[str, gb.BinFile] = {}
        self.cur_bins: dict[str, gb.BinFile] = {}
        self.dirty_bins: dict[str, bool] = {k: False for k in self._bin_specs}

        for slot, rel in self._bin_specs.items():
            vp = self.van_gd / rel
            if not vp.is_file():
                raise FileNotFoundError(f"缺少原版核心数据文件: {vp}")
            vbf = gb.read_bin(vp)
            self.van_bins[slot] = vbf
            mp_file = (self.mod_gd / rel) if self.mod_gd else None
            if mp_file is not None and mp_file.is_file():
                bbf = gb.read_bin(mp_file)
            else:
                bbf = copy.deepcopy(vbf)
            self.base_bins[slot] = bbf
            self.cur_bins[slot] = copy.deepcopy(bbf)

        # Catalogs for display names & picker dialogs
        self._item_skill_sess = item_skill_session
        self._cn_names: dict[str, str] = self._load_json_dict(self.van_root / "chinese_names.json")
        self._unit_ids: dict[str, Any] = self._load_json_dict(self.van_root / "unit_ids.json")
        self._job_ids: dict[str, Any] = self._load_json_dict(self.van_root / "job_ids.json")
        self._item_msgs = self._load_catalog_msgs("Item.msbt.zst", "item_ids.json")
        self._skill_msgs = self._load_catalog_msgs("Skill.msbt.zst", "skill_ids.json")
        clan_p = self._find_msg_file(self.mod_data_root, "Clan.msbt.zst") or self._find_msg_file(self.van_root, "Clan.msbt.zst")
        self._clan_msgs = msbt.load_doc(str(clan_p)).get_texts(preserve_args=False) if clan_p else {}
        self._job_names = self._load_job_names()
        self._job_meta = self._load_job_meta()
        self._item_keys = self._load_bin_keys("Item.bin", "アイテム")
        self._skill_keys = self._load_bin_keys("Skill.bin", "スキル")
        self._known_skill_keys: set[str] = set(self._skill_keys)
        van_sk_p = self.van_gd / "Skill.bin"
        if van_sk_p.is_file():
            try:
                vt_sk = gb.read_bin(van_sk_p).table("スキル")
                if vt_sk is not None:
                    self._known_skill_keys |= {r.key for r in vt_sk.rows if r.key}
            except Exception:
                pass
        self._absorb_live_skill_keys()

        # Editable CNzh MSBT docs: Person.msbt.zst & Roster.msbt.zst
        self.van_msg_paths: dict[str, Path | None] = {
            "person": self._find_msg_file(self.van_root, "Person.msbt.zst"),
            "roster": self._find_msg_file(self.van_root, "Roster.msbt.zst"),
        }
        self.msg_docs: dict[str, msbt.MsbtDocument | None] = {}
        self._van_msg_docs: dict[str, msbt.MsbtDocument | None] = {}
        self._van_msgs: dict[str, dict[str, str]] = {}
        self._van_arg_labels: dict[str, set[str]] = {}
        self._van_arg_segments: dict[str, dict[str, list[str | int]]] = {}
        self._base_msgs: dict[str, dict[str, str]] = {}
        self._base_arg_labels: dict[str, set[str]] = {}
        self._base_arg_segments: dict[str, dict[str, list[str | int]]] = {}
        self.dirty_msgs: dict[str, bool] = {"person": False, "roster": False}
        for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
            vp = self.van_msg_paths[mkey]
            if vp and vp.is_file():
                vdoc = msbt.load_doc(str(vp))
                self._van_msg_docs[mkey] = vdoc
                vt, va, vs = msbt.read_doc_arg_data(vdoc, replace_tilde=True)
            else:
                self._van_msg_docs[mkey] = None
                vt, va, vs = {}, set(), {}
            self._van_msgs[mkey] = vt
            self._van_arg_labels[mkey] = va
            self._van_arg_segments[mkey] = vs
            mod_p = self._find_msg_file(self.mod_data_root, fname) if self.mod_data_root else None
            src_p = mod_p if (mod_p and mod_p.is_file()) else vp
            if src_p and src_p.is_file():
                doc = msbt.load_doc(str(src_p))
                self.msg_docs[mkey] = doc
                bt, ba, bs = msbt.read_doc_arg_data(doc, replace_tilde=True)
                self._base_msgs[mkey] = bt
                self._base_arg_labels[mkey] = ba
                self._base_arg_segments[mkey] = bs
            else:
                self.msg_docs[mkey] = None
                self._base_msgs[mkey] = {}
                self._base_arg_labels[mkey] = set()
                self._base_arg_segments[mkey] = {}

        # Route B Spine portrait assets: {face_id: source_dir_path}
        self.staged_portraits: dict[str, Path] = {}
        self.existing_mod_portraits: dict[str, Path] = {}
        if self.mod_data_root is not None:
            face_root = self.mod_data_root / "UI" / "Face"
            if face_root.is_dir():
                for child in sorted(face_root.iterdir()):
                    if child.is_dir() and not child.name.startswith("."):
                        self.existing_mod_portraits[child.name] = child

        self._rebuild_baseline_caches()

    # ------------------------------------------------------------------
    # Internal loaders & baseline caches
    # ------------------------------------------------------------------

    @staticmethod
    def _load_json_dict(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _find_msg_file(root: Path | None, filename: str) -> Path | None:
        if root is None:
            return None
        for cand in (root / "Msg" / "CNzh" / filename, root / "CNzh" / filename):
            if cand.is_file():
                return cand
        return None

    def _load_catalog_msgs(self, msbt_name: str, fallback_json: str) -> dict[str, str]:
        out: dict[str, str] = {}
        jdata = self._load_json_dict(self.van_root / fallback_json)
        for k, info in jdata.items():
            if isinstance(info, dict):
                nm = info.get("cn") or info.get("zh") or info.get("en") or info.get("jp")
                if nm:
                    out[k] = str(nm)
        for root in (self.van_root, self.mod_data_root):
            p = self._find_msg_file(root, msbt_name)
            if p is not None:
                out.update(msbt.load_doc(str(p)).get_texts(preserve_args=False))
        return out

    def _absorb_live_skill_keys(self) -> None:
        iss = self._item_skill_sess
        if iss is not None and getattr(iss, "cur_skill_bf", None) is not None:
            stbl = iss.cur_skill_bf.table("スキル")
            if stbl is not None:
                self._known_skill_keys |= {r.key for r in stbl.rows if r.key}

    def _load_bin_keys(self, bin_name: str, table_name: str) -> list[str]:
        p = (self.mod_gd / bin_name) if (self.mod_gd and (self.mod_gd / bin_name).is_file()) else (self.van_gd / bin_name)
        if not p.is_file():
            return []
        bf = gb.read_bin(p)
        tbl = bf.table(table_name)
        return [r.key for r in tbl.rows if r.key] if tbl else []

    def _load_job_names(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for h_or_k, info in self._job_ids.items():
            if isinstance(info, dict):
                jid = info.get("jp") or info.get("id") or h_or_k
                nm = info.get("cn") or info.get("zh") or info.get("en") or jid
                out[str(jid)] = str(nm)
        jp = self._find_msg_file(self.van_root, "Job.msbt.zst")
        job_msgs = msbt.load_doc(str(jp)).get_texts(preserve_args=False) if jp else {}
        jbin = self.van_gd / "Job.bin"
        if jbin.is_file():
            tbl = gb.read_bin(jbin).table("兵種")
            if tbl is not None:
                for r in tbl.rows:
                    if not r.key:
                        continue
                    mkey = str(r.values.get("名前", ""))
                    if mkey in job_msgs and job_msgs[mkey]:
                        out[r.key] = job_msgs[mkey]
                    elif r.key not in out:
                        out[r.key] = self._cn_names.get(r.key, r.key.removeprefix("JID_"))
        return out

    def _load_job_meta(self) -> dict[str, dict[str, Any]]:
        meta: dict[str, dict[str, Any]] = {}
        jbin = (self.mod_gd / "Job.bin") if (self.mod_gd and (self.mod_gd / "Job.bin").is_file()) else (self.van_gd / "Job.bin")
        if jbin.is_file():
            tbl = gb.read_bin(jbin).table("兵種")
            if tbl is not None:
                for r in tbl.rows:
                    if not r.key:
                        continue
                    meta[r.key] = {
                        "jid": r.key,
                        "name": self.job_name(r.key),
                        "rank": int(r.values.get("ランク", 0)),
                        "sex": int(r.values.get("性別", 0)),
                        "move_type": int(r.values.get("移動タイプ", 0)),
                        "mount": str(r.values.get("乗り物", "") or ""),
                        "is_dismount": r.key.endswith("下馬"),
                        "dismount_jid": "",
                    }
        for jid, info in meta.items():
            if not info["is_dismount"]:
                dm = f"{jid}下馬"
                if dm in meta:
                    info["dismount_jid"] = dm
        return meta

    def _rebuild_baseline_caches(self) -> None:
        vt = self.van_bins["person"].table("個人")
        bt = self.base_bins["person"].table("個人")
        assert vt is not None and bt is not None
        self._van_person_map = {r.key: r.values for r in vt.rows if r.key}
        self._base_person_map = {r.key: r.values for r in bt.rows if r.key}

        vg = self.van_bins["growth"].table("成長リスト")
        bg = self.base_bins["growth"].table("成長リスト")
        assert vg is not None and bg is not None
        self._van_growth_list_map = {
            g.name: [copy.deepcopy(r.values) for r in g.rows]
            for g in vg.groups if g.name
        }
        self._base_growth_list_map = {
            g.name: [copy.deepcopy(r.values) for r in g.rows]
            for g in bg.groups if g.name
        }

    # ------------------------------------------------------------------
    # Table accessors & name resolution
    # ------------------------------------------------------------------

    def person_table(self) -> gb.Table:
        t = self.cur_bins["person"].table("個人")
        assert t is not None
        return t

    def growth_learn_table(self) -> gb.Table:
        t = self.cur_bins["growth"].table("技能習得")
        assert t is not None
        return t

    def growth_list_table(self) -> gb.Table:
        t = self.cur_bins["growth"].table("成長リスト")
        assert t is not None
        return t

    def asset_rules_table(self) -> gb.Table:
        t = self.cur_bins["asset"].table("アセットテーブル")
        assert t is not None
        return t

    def asset_appearance_table(self) -> gb.Table:
        t = self.cur_bins["asset"].table("容姿情報")
        assert t is not None
        return t

    def asset_condset_table(self) -> gb.Table:
        t = self.cur_bins["asset"].table("条件セット")
        assert t is not None
        return t

    def profile_table(self) -> gb.Table:
        t = self.cur_bins["profile"].table("プロフィール")
        assert t is not None
        return t

    def profile_order_table(self) -> gb.Table | None:
        return self.cur_bins["profile"].table("キャラ表示順")

    def reliance_matrix_table(self) -> gb.Table:
        t = self.cur_bins["reliance"].table("支援一覧")
        assert t is not None
        return t

    def reliance_conv_table(self) -> gb.Table | None:
        return self.cur_bins["reliance"].table("支援会話")

    def costume_table(self) -> gb.Table:
        t = self.cur_bins["costume"].table("衣装制限")
        assert t is not None
        return t

    def has_unsaved_changes(self) -> bool:
        return any(self.dirty_bins.values()) or any(self.dirty_msgs.values()) or bool(self.staged_portraits)

    def unsaved_summary(self) -> list[str]:
        items = [self._bin_specs[k] for k, v in self.dirty_bins.items() if v]
        if self.dirty_msgs["person"]:
            items.append("Person.msbt.zst")
        if self.dirty_msgs["roster"]:
            items.append("Roster.msbt.zst")
        if self.staged_portraits:
            items.append(f"Spine立绘({len(self.staged_portraits)})")
        return items

    def find_person_row(self, pid: str) -> gb.Row | None:
        for r in self.person_table().rows:
            if r.key == pid:
                return r
        return None

    def msg_text(self, doc_key: str, label: str) -> str:
        if not label:
            return ""
        doc = self.msg_docs.get(doc_key)
        if doc is not None and label in doc.labels:
            return msbt._decode_doc_arg_entry(doc, label, replace_tilde=True)
        return self._van_msgs.get(doc_key, {}).get(label, "")

    def set_msg_text(self, doc_key: str, label: str, text: str) -> None:
        doc = self.msg_docs.get(doc_key)
        if doc is None or not label:
            return
        van_args = self._van_arg_labels.get(doc_key, set())
        if ic.ItemConfigSession._update_doc_msg_text(doc, van_args, label, text):
            self.dirty_msgs[doc_key] = True
            self._edit_seq += 1

    def person_name(self, pid: str) -> str:
        row = self.find_person_row(pid)
        if row is not None:
            mpid = str(row.values.get("名前", ""))
            txt = self.msg_text("person", mpid)
            if txt:
                return txt
        if pid in self._cn_names:
            return self._cn_names[pid]
        return pid.removeprefix("PID_")

    def job_name(self, jid: str) -> str:
        if not jid:
            return ""
        return self._job_names.get(jid, jid.removeprefix("JID_"))

    def _ensure_item_skill_helper(self) -> ic.ItemConfigSession:
        if self._item_skill_sess is None:
            self._item_skill_sess = ic.ItemConfigSession(self.van_root, self.mod_data_root)
        return self._item_skill_sess

    def item_name(self, iid: str) -> str:
        if not iid:
            return ""
        helper = self._ensure_item_skill_helper()
        raw = helper.item_name(iid)
        return raw.replace("{0}", "").strip()

    def describe_item(self, iid: str) -> dict[str, Any]:
        """Return localized Chinese name and concise stat/help summary for an IID_* item."""
        helper = self._ensure_item_skill_helper()
        row = helper.find_item_row(iid)
        name = self.item_name(iid)
        if row is None:
            return {"iid": iid, "name": name, "summary": "未找到该物品定义"}
        v = row.values
        _fg, kind_lbl = ic.classify_item(iid, int(v.get("種類", 15)), int(v.get("用途", 0)))
        parts: list[str] = [kind_lbl]
        stats: list[str] = []
        if v.get("威力"):
            stats.append(f"威力{v['威力']}")
        if v.get("命中"):
            stats.append(f"命中{v['命中']}")
        if v.get("必殺"):
            stats.append(f"必杀{v['必殺']}")
        if v.get("内射程") or v.get("外射程"):
            stats.append(f"射程{v.get('内射程', 0)}～{v.get('外射程', 0)}")
        if v.get("耐久"):
            stats.append(f"耐久{v['耐久']}")
        if stats:
            parts.append(" / ".join(stats))
        eq_sids = [s for s in (v.get("装備スキル") or []) if s]
        if eq_sids:
            parts.append("自带[" + ", ".join(self.skill_name(s) for s in eq_sids) + "]")
        use_sid = str(v.get("使用スキル") or "")
        if use_sid:
            parts.append(f"战技[{self.skill_name(use_sid)}]")
        help_txt = helper.item_help_preview(row)
        if help_txt:
            parts.append(help_txt)
        return {"iid": iid, "name": name, "summary": "；".join(parts)}

    def skill_name(self, sid: str) -> str:
        if not sid:
            return ""
        return self._ensure_item_skill_helper().skill_name(sid)

    def describe_skill(self, sid: str) -> dict[str, Any] | None:
        if not sid:
            return None
        return self._ensure_item_skill_helper().describe_skill(sid)

    def item_picker_entries(self) -> list[tuple[str, str, str, str]]:
        return self._ensure_item_skill_helper().item_picker_entries()

    def skill_picker_entries(self) -> list[tuple[str, str, str]]:
        return list(self._ensure_item_skill_helper().all_skills)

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

    def clan_name(self, bid: str) -> str:
        if not bid:
            return ""
        ctbl = self.cur_bins["profile"].table("所属")
        if ctbl is not None:
            for r in ctbl.rows:
                if r.key == bid:
                    mkey = str(r.values.get("クラン名", ""))
                    if mkey in self._clan_msgs and self._clan_msgs[mkey]:
                        return self._clan_msgs[mkey]
        return bid.removeprefix("BID_")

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

    def model_owner_hints(self) -> dict[str, dict[str, str]]:
        """Map body/head/hair/voice/face IDs to representative character Chinese names."""
        # Reverse-index AID/PID tokens -> Chinese person name
        token_owner: dict[str, str] = {}
        for r in self.person_table().rows:
            if not r.key or r.key.startswith("PID_EN_"):
                continue
            pname = self.person_name(r.key)
            token_owner.setdefault(r.key, pname)
            for tok in str(r.values.get("アセットフラグ", "")).split(","):
                t = tok.strip()
                if t and (t not in token_owner or r.values.get("通し番号", 0)):
                    token_owner[t] = pname

        hints: dict[str, dict[str, list[str]]] = {
            "body": {},
            "head": {},
            "hair": {},
            "voice": {},
            "face": {},
        }
        app_owners: dict[str, list[str]] = {}
        for r in self.asset_rules_table().rows:
            conds = r.values.get("条件") or []
            owners: list[str] = []
            for cl in conds:
                for tok in cl:
                    if tok in token_owner and token_owner[tok] not in owners:
                        owners.append(token_owner[tok])
            if not owners:
                continue
            for field, bucket in (("体モデル", "body"), ("頭モデル", "head"), ("髪モデル", "hair")):
                val = str(r.values.get(field, ""))
                if val:
                    lst = hints[bucket].setdefault(val, [])
                    for o in owners:
                        if o not in lst and len(lst) < 3:
                            lst.append(o)
            app_ref = str(r.values.get("容姿", ""))
            if app_ref:
                lst = app_owners.setdefault(app_ref, [])
                for o in owners:
                    if o not in lst and len(lst) < 3:
                        lst.append(o)

        for r in self.asset_appearance_table().rows:
            owners = app_owners.get(r.key.removeprefix("FID_"), []) or app_owners.get(r.key, [])
            if not owners:
                continue
            v = str(r.values.get("ボイス", ""))
            f = str(r.values.get("フェイス", "")).partition("_")[0]
            if v:
                lst = hints["voice"].setdefault(v, [])
                for o in owners:
                    if o not in lst and len(lst) < 3:
                        lst.append(o)
            if f:
                lst = hints["face"].setdefault(f, [])
                for o in owners:
                    if o not in lst and len(lst) < 3:
                        lst.append(o)

        return {
            bucket: {k: "/".join(v) for k, v in mp_dict.items()}
            for bucket, mp_dict in hints.items()
        }

    def resolve_value_hint(self, field_name: str, val: Any) -> str:
        """Return Chinese name / effect hint for any Person.bin raw field value."""
        if val in (None, "", 0, False, []):
            return ""
        if isinstance(val, list):
            flat: list[str] = []
            for x in val:
                if isinstance(x, list):
                    flat.extend(str(y) for y in x if y)
                elif x:
                    flat.append(str(x))
            hints = [self._resolve_single_token_hint(field_name, t) for t in flat[:6]]
            hints = [h for h in hints if h]
            if not hints:
                return ""
            return "；".join(hints) + (f" …(共{len(flat)}项)" if len(flat) > 6 else "")
        return self._resolve_single_token_hint(field_name, str(val))

    def _resolve_single_token_hint(self, field_name: str, tok: str) -> str:
        if not tok:
            return ""
        if tok.startswith("IID_"):
            d = self.describe_item(tok)
            return f"{d['name']} — {d['summary']}"
        if tok.startswith("SID_"):
            d = self.describe_skill(tok)
            return f"{d['name']}：{d['summary']}" if d else self.skill_name(tok)
        if tok.startswith("JID_"):
            return self.job_name(tok)
        if tok.startswith("PID_"):
            return self.person_name(tok)
        if tok.startswith("BID_"):
            return self.clan_name(tok)
        if tok.startswith("LID_"):
            return self.describe_learnset_group(tok)
        if tok.startswith("GLID_"):
            return self.describe_growth_list(tok)
        if tok.startswith("MPID_"):
            return self.msg_text("person", tok)
        if field_name == "性別" and tok.isdigit():
            return GENDER_LABELS.get(int(tok), "")
        return ""

    def all_job_ids(self) -> list[str]:
        return sorted(self._job_names.keys())

    def job_meta(self, jid: str) -> dict[str, Any]:
        if jid in self._job_meta:
            return self._job_meta[jid]
        return {
            "jid": jid,
            "name": self.job_name(jid),
            "rank": 0,
            "sex": 0,
            "move_type": 0,
            "mount": "",
            "is_dismount": jid.endswith("下馬"),
            "dismount_jid": "",
        }

    def dismount_pair(self, jid: str) -> str:
        return str(self.job_meta(jid).get("dismount_jid", ""))

    def expand_jobs_with_dismounts(self, jids: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in jids:
            jid = raw.strip()
            if not jid:
                continue
            if jid not in seen:
                out.append(jid)
                seen.add(jid)
            dm = self.dismount_pair(jid)
            if dm and dm not in seen:
                out.append(dm)
                seen.add(dm)
        return out

    def job_picker_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for jid in self.all_job_ids():
            entries.append(self.job_meta(jid))
        entries.sort(key=lambda e: (e["rank"], e["is_dismount"], e["jid"]))
        return entries

    def all_item_ids(self) -> list[str]:
        return list(self._item_keys)

    def all_skill_ids(self) -> list[str]:
        return list(self._skill_keys)

    def person_status(self, pid: str) -> PersonRowStatus:
        row = self.find_person_row(pid)
        serial = int(row.values.get("通し番号", 0)) if row is not None else 0
        if pid not in self._van_person_map:
            origin = "mod_added"
        elif row is not None and row.values != self._van_person_map[pid]:
            origin = "mod_modified"
        else:
            origin = "vanilla"
        unsaved = False
        if row is not None:
            if pid not in self._base_person_map:
                unsaved = True
            elif row.values != self._base_person_map[pid]:
                unsaved = True
        return PersonRowStatus(
            pid=pid,
            origin_status=origin,
            unsaved=unsaved,
            has_serial=serial > 0,
            serial=serial,
        )

    def person_picker_entries(self, filter_cat: str = "全部", search: str = "") -> list[dict[str, Any]]:
        q = search.strip().lower()
        entries: list[dict[str, Any]] = []
        for idx, r in enumerate(self.person_table().rows):
            if not r.key:
                continue
            st = self.person_status(r.key)
            if filter_cat == "仅 Mod 新增/修改" and st.origin_status == "vanilla":
                continue
            if filter_cat == "未保存修改" and not st.unsaved:
                continue
            if filter_cat == "有支援编号(自机)" and not st.has_serial:
                continue
            if filter_cat == "无编号(NPC/敌方)" and st.has_serial:
                continue

            cname = self.person_name(r.key)
            jid = str(r.values.get("兵種", ""))
            jname = self.job_name(jid)
            if q and q not in r.key.lower() and q not in cname.lower() and q not in jname.lower():
                continue
            entries.append({
                "index": idx,
                "pid": r.key,
                "name": cname,
                "job": jid,
                "job_name": jname,
                "serial": st.serial,
                "status": st,
            })
        return entries

    # ------------------------------------------------------------------
    # Linked AssetTable / Growth / Profile / Reliance / Costume Helpers
    # ------------------------------------------------------------------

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

    def find_primary_asset_rule(self, pid: str) -> gb.Row | None:
        rules = self.find_asset_rules_for_person(pid)
        if not rules:
            return None
        # Prefer a rule that defines head/body/hair or 容姿
        for r in rules:
            if r.values.get("容姿") or r.values.get("頭モデル") or r.values.get("体モデル"):
                return r
        return rules[0]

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
        app_ref = str(rule.values.get("容姿", "")) if rule is not None else ""
        app_row = self.find_appearance_row(app_ref)
        face_id = str(app_row.values.get("フェイス", "")) if app_row is not None else ""
        voice = str(app_row.values.get("ボイス", "")) if app_row is not None else ""
        face_prefix = face_id.partition("_")[0] if face_id else ""
        spine_dir = self.staged_portraits.get(face_prefix) or self.existing_mod_portraits.get(face_prefix)
        return {
            "rule": rule,
            "appearance_ref": app_ref,
            "appearance_row": app_row,
            "face_id": face_id,
            "voice": voice,
            "body_model": str(rule.values.get("体モデル", "")) if rule else "",
            "head_model": str(rule.values.get("頭モデル", "")) if rule else "",
            "hair_model": str(rule.values.get("髪モデル", "")) if rule else "",
            "anime": list(rule.values.get("アニメ", [])) if rule else [],
            "face_anime": str(rule.values.get("表情アニメ", "")) if rule else "",
            "body_scale": float(rule.values.get("全身", 1.0)) if rule else 1.0,
            "head_scale": float(rule.values.get("頭", 1.0)) if rule else 1.0,
            "skin_color": int(rule.values.get("肌カラー", 0)) if rule else 0,
            "hair_color": int(rule.values.get("髪カラー", 0)) if rule else 0,
            "eye_color": int(rule.values.get("目基本色", 0)) if rule else 0,
            "mask0": int(rule.values.get("マスク０", 0)) if rule else 0,
            "mask1": int(rule.values.get("マスク１", 0)) if rule else 0,
            "mask2": int(rule.values.get("マスク２", 0)) if rule else 0,
            "spine_dir": str(spine_dir) if spine_dir else "",
            "spine_staged": face_prefix in self.staged_portraits,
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

    def find_profile_row(self, pid: str) -> gb.Row | None:
        prow = self.find_person_row(pid)
        if prow is None:
            return None
        prfid = str(prow.values.get("プロフィール", ""))
        if not prfid:
            return None
        for r in self.profile_table().rows:
            if r.key == prfid:
                return r
        return None

    def find_costume_restrictions(self, pid: str) -> list[tuple[int, gb.Row]]:
        return [
            (i, r)
            for i, r in enumerate(self.costume_table().rows)
            if r.values.get("禁止キャラ") == pid
        ]

    def find_support_conversations(self, pid: str) -> list[gb.Row]:
        tbl = self.reliance_conv_table()
        if tbl is None:
            return []
        return [
            r for r in tbl.rows
            if r.values.get("対象１") == pid or r.values.get("対象２") == pid
        ]

    # ------------------------------------------------------------------
    # Creation / Cloning (Route B One-Click Scaffolding)
    # ------------------------------------------------------------------

    def clone_or_create_person(
        self,
        template_pid: str,
        new_pid: str,
        *,
        name_zh: str,
        short_ident: str,
        allocate_serial: bool = False,
        face_id: str | None = None,
        voice_id: str | None = None,
        spine_dir: Path | None = None,
        clone_growth: bool = True,
        clone_profile: bool = True,
        clone_asset: bool = True,
    ) -> dict[str, Any]:
        """Create a brand-new playable/NPC character by cloning a template Person + Route B linked records."""
        errs = ma.check_pid_hash_collisions(self.cur_bins["person"], new_pid)
        if errs:
            raise ValueError("；".join(errs))

        tpl_row = self.find_person_row(template_pid)
        if tpl_row is None:
            raise KeyError(f"找不到模板角色: {template_pid}")

        short = short_ident.strip() or new_pid.removeprefix("PID_")
        suffix = new_pid.removeprefix("PID_")
        new_mpid = f"MPID_{suffix}"

        ptbl = self.person_table()
        new_row = copy.deepcopy(tpl_row)
        new_row.key = new_pid
        new_row.idx = len(ptbl.rows)
        max_excel = max((r.excel_row for r in ptbl.rows), default=0)
        new_row.excel_row = max_excel + 1

        new_row.values["名前"] = new_mpid
        new_row.values["識別子"] = short
        new_row.values["オリジナル"] = ""
        new_row.values["プリセット"] = ""
        new_row.values["アセット流用"] = ""

        # Serial slot & Reliance matrix expansion
        assigned_serial = 0
        new_rid = ""
        if allocate_serial:
            slots = ma.available_serial_slots(self.cur_bins["person"])
            if not slots:
                raise ValueError("Person.通し番号 已无可用空位")
            assigned_serial = slots[0]
            new_row.values["通し番号"] = assigned_serial
            new_rid = f"RID_{suffix}"
            new_row.values["支援関係"] = new_rid
            self._append_reliance_row(new_rid)
        else:
            new_row.values["通し番号"] = 0
            new_row.values["支援関係"] = ""

        # AssetTable: AID_<suffix>, FID_<suffix>, and cloned visual rule
        if clone_asset:
            aid_token = f"AID_{suffix}"
            fid_key = f"FID_{suffix}"
            new_row.values["アセットフラグ"] = aid_token

            tpl_asset = self.linked_asset_summary(template_pid)
            chosen_voice = voice_id if voice_id is not None else (tpl_asset["voice"] or "Kai0")
            chosen_face = face_id if face_id is not None else (tpl_asset["face_id"] or f"{suffix}Port")

            # Add 条件セット entry if not present
            ctbl = self.asset_condset_table()
            if not any(r.key == aid_token for r in ctbl.rows):
                crow = gb.Row(
                    key=aid_token,
                    idx=len(ctbl.rows),
                    kind_flag=1,
                    sub_flag=0,
                    excel_row=max((r.excel_row for r in ctbl.rows), default=0) + 1,
                    extra_q3=0,
                    values={"条件": []},
                    in_sheet_tbl=True,
                )
                ctbl.rows.append(crow)

            # Add 容姿情報 entry
            atbl = self.asset_appearance_table()
            tpl_app = tpl_asset["appearance_row"] or atbl.rows[0]
            new_app = copy.deepcopy(tpl_app)
            new_app.key = fid_key
            new_app.idx = len(atbl.rows)
            new_app.excel_row = max((r.excel_row for r in atbl.rows), default=0) + 1
            new_app.values["ボイス"] = chosen_voice
            new_app.values["フェイス"] = chosen_face
            atbl.rows.append(new_app)

            # Add アセットテーブル rule with unique sheet key for G0TP .plan compatibility
            rtbl = self.asset_rules_table()
            tpl_rule = tpl_asset["rule"] or rtbl.rows[0]
            new_rule = copy.deepcopy(tpl_rule)
            new_rule.key = self._next_asset_rule_key(suffix)
            new_rule.idx = len(rtbl.rows)
            new_rule.excel_row = max((r.excel_row for r in rtbl.rows), default=0) + 1
            new_rule.in_sheet_tbl = True
            new_rule.values["条件"] = [[aid_token]]
            new_rule.values["容姿"] = suffix
            rtbl.rows.append(new_rule)
            self.dirty_bins["asset"] = True

            if spine_dir is not None and chosen_face:
                face_prefix = chosen_face.partition("_")[0]
                self.import_spine_portrait(face_prefix, spine_dir)

        # Growth: LID_<suffix> & GLID_<suffix>
        if clone_growth:
            new_lid = f"LID_{suffix}"
            new_glid = f"GLID_{suffix}"
            src_lids = [x for x in (tpl_row.values.get("技能習得") or []) if x != "LID_汎用"]
            src_lid = src_lids[0] if src_lids else "LID_カイ"
            self._clone_growth_group(self.growth_learn_table(), src_lid, new_lid)
            new_row.values["技能習得"] = ["LID_汎用", new_lid]

            src_glid = str(tpl_row.values.get("成長リスト", "")) or "GLID_カイ"
            self._clone_growth_group(self.growth_list_table(), src_glid, new_glid)
            new_row.values["成長リスト"] = new_glid
            self.dirty_bins["growth"] = True

        # Profile: PRF_<suffix> + Roster MSBT + キャラ表示順
        if clone_profile:
            new_prfid = f"PRF_{suffix}"
            src_prf = self.find_profile_row(template_pid) or self.profile_table().rows[0]
            pftbl = self.profile_table()
            new_prf = copy.deepcopy(src_prf)
            new_prf.key = new_prfid
            new_prf.idx = len(pftbl.rows)
            new_prf.excel_row = max((r.excel_row for r in pftbl.rows), default=0) + 1
            new_prf.values["条件\n※ 基本的に不可逆なのでON/OFFされるフラグを条件にしない\n※ 「○部以降＋○章以降」は判定できなくなるので使用しない"] = []
            new_prf.values["グループ識別子"] = ""
            new_prf.values["施設会話用識別子"] = short
            pos_lbl = f"MID_Roster_Position_{short}_001"
            hobby_lbl = f"MID_Roster_Hobby_{short}_001"
            like_lbl = f"MID_Roster_Like_{short}_001"
            dislike_lbl = f"MID_Roster_Dislike_{short}_001"
            career_lbl = f"MID_Roster_Career_{short}_001"
            new_prf.values["肩書"] = pos_lbl
            new_prf.values["趣味"] = hobby_lbl
            new_prf.values["好きなもの"] = like_lbl
            new_prf.values["嫌いなもの"] = dislike_lbl
            new_prf.values["経歴"] = [career_lbl]
            pftbl.rows.append(new_prf)
            new_row.values["プロフィール"] = new_prfid

            ord_tbl = self.profile_order_table()
            if ord_tbl is not None and not any(r.key == new_mpid for r in ord_tbl.rows):
                max_ord = max((int(r.values.get("CNzh", 0)) for r in ord_tbl.rows), default=1700)
                ord_row = gb.Row(
                    key=new_mpid,
                    idx=len(ord_tbl.rows),
                    kind_flag=1,
                    sub_flag=0,
                    excel_row=max((r.excel_row for r in ord_tbl.rows), default=0) + 1,
                    extra_q3=0,
                    values={f.unique_name: max_ord + 10 for f in ord_tbl.fields},
                    in_sheet_tbl=True,
                )
                ord_tbl.rows.append(ord_row)
            self.dirty_bins["profile"] = True

            self.set_msg_text("roster", pos_lbl, f"{name_zh}的称号")
            self.set_msg_text("roster", hobby_lbl, "未填写")
            self.set_msg_text("roster", like_lbl, "未填写")
            self.set_msg_text("roster", dislike_lbl, "未填写")
            self.set_msg_text("roster", career_lbl, f"{name_zh}加入队伍。")

        ptbl.rows.append(new_row)
        self.dirty_bins["person"] = True
        self._edit_seq += 1
        self.set_msg_text("person", new_mpid, name_zh)

        return {
            "pid": new_pid,
            "mpid": new_mpid,
            "serial": assigned_serial,
            "rid": new_rid,
            "row_index": new_row.idx,
        }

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

    def _append_reliance_row(self, new_rid: str) -> None:
        rtbl = self.reliance_matrix_table()
        if any(r.key == new_rid for r in rtbl.rows):
            return
        col = "相性(縦軸と横軸の並び、数を揃える)"
        for r in rtbl.rows:
            r.values[col] = list(r.values[col]) + [0]
        new_len = len(rtbl.rows) + 1
        new_row = gb.Row(
            key=new_rid,
            idx=len(rtbl.rows),
            kind_flag=1,
            sub_flag=0,
            excel_row=max((r.excel_row for r in rtbl.rows), default=0) + 1,
            extra_q3=0,
            values={col: [0] * new_len},
            in_sheet_tbl=True,
        )
        rtbl.rows.append(new_row)
        self.dirty_bins["reliance"] = True

    # ------------------------------------------------------------------
    # Targeted Editing Methods
    # ------------------------------------------------------------------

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

    def update_person_row(
        self,
        pid: str,
        updates: dict[str, Any],
        *,
        name_zh: str | None = None,
    ) -> None:
        self._absorb_live_skill_keys()
        row = self.find_person_row(pid)
        if row is None:
            raise KeyError(f"未找到角色: {pid}")
        ptbl = self.person_table()
        fmap = {f.unique_name: f for f in ptbl.fields}
        # Phase 1: validate and coerce all fields before mutating anything
        coerced_updates: dict[str, Any] = {}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is None:
                raise KeyError(f"Person 表不存在字段: {fname}")
            if fdef.ftype in ("string", "data", "ref") and isinstance(raw_val, str) and " — " in raw_val:
                raw_val = raw_val.split(" — ", 1)[0].strip()
            if fname == "通し番号":
                new_ser = int(ic.coerce_field_value(fdef.ftype, raw_val))
                old_ser = int(row.values.get("通し番号", 0))
                if new_ser != old_ser and new_ser > 0:
                    clash = next(
                        (r.key for r in ptbl.rows if r.key != pid and int(r.values.get("通し番号", 0)) == new_ser),
                        None,
                    )
                    if clash is not None:
                        raise ValueError(f"通し番号 {new_ser} 已被角色 {clash} 占用")
                coerced = new_ser
            else:
                coerced = ic.coerce_field_value(fdef.ftype, raw_val)
            coerced_updates[fname] = coerced

        # Phase 2: apply validated updates atomically
        changed = False
        for fname, coerced in coerced_updates.items():
            if row.values.get(fname) != coerced:
                row.values[fname] = coerced
                changed = True
        if changed:
            self.dirty_bins["person"] = True
            self._edit_seq += 1
        if name_zh is not None:
            mpid = str(row.values.get("名前", ""))
            if mpid:
                self.set_msg_text("person", mpid, name_zh)

    def update_asset_appearance(
        self,
        pid: str,
        rule_updates: dict[str, Any],
        appearance_updates: dict[str, Any],
    ) -> None:
        """Update or materialize the character's AssetTable rule & 容姿情報 row."""
        prow = self.find_person_row(pid)
        if prow is None:
            raise KeyError(f"未找到角色: {pid}")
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

        rule = self.find_primary_asset_rule(pid)
        if rule is None:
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
            self.dirty_bins["asset"] = True

        for k, coerced in coerced_rule.items():
            if rule.values.get(k) != coerced:
                rule.values[k] = coerced
                self.dirty_bins["asset"] = True

        if coerced_app:
            app_ref = str(rule.values.get("容姿", "")) or suffix
            if rule.values.get("容姿") != app_ref:
                rule.values["容姿"] = app_ref
                self.dirty_bins["asset"] = True
            app_row = self.find_appearance_row(app_ref)
            if app_row is None:
                fid = app_ref if app_ref.startswith("FID_") else f"FID_{app_ref}"
                app_row = copy.deepcopy(atbl.rows[0])
                app_row.key = fid
                app_row.idx = len(atbl.rows)
                app_row.excel_row = max((r.excel_row for r in atbl.rows), default=0) + 1
                atbl.rows.append(app_row)
                self.dirty_bins["asset"] = True
            for k, coerced in coerced_app.items():
                if app_row.values.get(k) != coerced:
                    app_row.values[k] = coerced
                    self.dirty_bins["asset"] = True

    def apply_person_bundle_edits(
        self,
        pid: str,
        *,
        person_updates: dict[str, Any],
        name_zh: str | None = None,
        append_reliance_rid: str | None = None,
        rule_updates: dict[str, Any] | None = None,
        app_updates: dict[str, Any] | None = None,
        profile_updates: dict[str, Any] | None = None,
        roster_texts: dict[str, str] | None = None,
    ) -> None:
        """Validate all Person / Reliance / AssetTable / Profile inputs before mutating any state."""
        row = self.find_person_row(pid)
        if row is None:
            raise KeyError(f"未找到角色: {pid}")
        ptbl = self.person_table()
        pfmap = {f.unique_name: f for f in ptbl.fields}
        for fname, raw_val in person_updates.items():
            fdef = pfmap.get(fname)
            if fdef is None:
                raise KeyError(f"Person 表不存在字段: {fname}")
            if fdef.ftype in ("string", "data", "ref") and isinstance(raw_val, str) and " — " in raw_val:
                raw_val = raw_val.split(" — ", 1)[0].strip()
            if fname == "通し番号":
                new_ser = int(ic.coerce_field_value(fdef.ftype, raw_val))
                old_ser = int(row.values.get("通し番号", 0))
                if new_ser != old_ser and new_ser > 0:
                    clash = next(
                        (r.key for r in ptbl.rows if r.key != pid and int(r.values.get("通し番号", 0)) == new_ser),
                        None,
                    )
                    if clash is not None:
                        raise ValueError(f"通し番号 {new_ser} 已被角色 {clash} 占用")
            else:
                ic.coerce_field_value(fdef.ftype, raw_val)

        if rule_updates:
            rfmap = {f.unique_name: f for f in self.asset_rules_table().fields}
            for k, v in rule_updates.items():
                fdef = rfmap.get(k)
                if fdef is not None:
                    parse_rgba_hex(v) if fdef.ftype == "color" else ic.coerce_field_value(fdef.ftype, v)

        if app_updates:
            afmap = {f.unique_name: f for f in self.asset_appearance_table().fields}
            for k, v in app_updates.items():
                fdef = afmap.get(k)
                if fdef is not None:
                    ic.coerce_field_value(fdef.ftype, v)

        if "プロフィール" in person_updates:
            raw_prf = person_updates["プロフィール"]
            target_prfid = raw_prf.split(" — ", 1)[0].strip() if isinstance(raw_prf, str) else str(raw_prf or "")
        else:
            target_prfid = str(row.values.get("プロフィール", ""))
        prf = (
            next((r for r in self.profile_table().rows if r.key == target_prfid), None)
            if target_prfid
            else None
        )
        if (profile_updates or roster_texts) and prf is None:
            raise KeyError(f"角色 {pid} 未关联 Profile 记录")
        if prf is not None and profile_updates:
            prf_map = {f.unique_name: f for f in self.profile_table().fields}
            for k, v in profile_updates.items():
                fdef = prf_map.get(k)
                if fdef is not None:
                    ic.coerce_field_value(fdef.ftype, v)

        # Phase 2: all validations passed; apply updates
        self.update_person_row(pid, person_updates, name_zh=name_zh)
        if append_reliance_rid:
            self._append_reliance_row(append_reliance_rid)
        if rule_updates or app_updates:
            self.update_asset_appearance(pid, rule_updates or {}, app_updates or {})
        if prf is not None and (profile_updates or roster_texts):
            self.update_profile_row(pid, profile_updates or {}, roster_texts=roster_texts)

    def update_profile_row(
        self,
        pid: str,
        updates: dict[str, Any],
        *,
        roster_texts: dict[str, str] | None = None,
    ) -> None:
        prf = self.find_profile_row(pid)
        if prf is None:
            raise KeyError(f"角色 {pid} 未关联 Profile 记录")
        ptbl = self.profile_table()
        fmap = {f.unique_name: f for f in ptbl.fields}
        coerced_updates: dict[str, Any] = {}
        for k, v in updates.items():
            fdef = fmap.get(k)
            if fdef is not None:
                coerced_updates[k] = ic.coerce_field_value(fdef.ftype, v)
        for k, coerced in coerced_updates.items():
            if prf.values.get(k) != coerced:
                prf.values[k] = coerced
                self.dirty_bins["profile"] = True
        if roster_texts:
            for lbl, txt in roster_texts.items():
                if lbl:
                    self.set_msg_text("roster", lbl, txt)

    def add_costume_restriction(self, pid: str, job_id: str = "", skill_id: str = "") -> None:
        self._absorb_live_skill_keys()
        ctbl = self.costume_table()
        row = gb.Row(
            key="",
            idx=len(ctbl.rows),
            kind_flag=1,
            sub_flag=0,
            excel_row=max((r.excel_row for r in ctbl.rows), default=0) + 1,
            extra_q3=0,
            values={
                "禁止キャラ": pid,
                "禁止兵種": job_id,
                "禁止スキル": skill_id,
                "禁止条件": [],
            },
            in_sheet_tbl=False,
        )
        ctbl.rows.append(row)
        self.dirty_bins["costume"] = True

    def remove_costume_restriction(self, row_index: int) -> None:
        ctbl = self.costume_table()
        if 0 <= row_index < len(ctbl.rows):
            ctbl.rows.pop(row_index)
            for i, r in enumerate(ctbl.rows):
                r.idx = i
            self.dirty_bins["costume"] = True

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

    def remove_learnset_entry(self, lid_group: str, row_idx_in_group: int) -> None:
        ltbl = self.growth_learn_table()
        grp = next((g for g in ltbl.groups if g.name == lid_group), None)
        if grp is None or not (0 <= row_idx_in_group < len(grp.rows)):
            return
        grp.rows.pop(row_idx_in_group)
        for i, r in enumerate(grp.rows):
            r.idx = i
        self.dirty_bins["growth"] = True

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

    def remove_growth_list_step(self, glid: str, category: int, level_col: str) -> None:
        grp = self.find_growth_list_group(glid)
        if grp is None or level_col not in GROWTH_LIST_LEVELS:
            return
        row = next((r for r in grp.rows if int(r.values.get("カテゴリ", -1)) == category), None)
        if row is not None and row.values.get(level_col, ""):
            row.values[level_col] = ""
            self.dirty_bins["growth"] = True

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
                    return
            raise ValueError(f"未找到可还原的成长表: {glid}")
        cur_grp = self.find_growth_list_group(glid)
        if cur_grp is None:
            gtbl.groups.append(copy.deepcopy(base_grp))
        else:
            cur_grp.rows = copy.deepcopy(base_grp.rows)
        self.dirty_bins["growth"] = True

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

    def import_spine_portrait(self, face_id: str, src_dir: Path) -> dict[str, Any]:
        """Validate a Spine 4.1.x portrait folder and stage it for export/save."""
        info = ma.validate_spine_portrait_dir(Path(src_dir), expected_face_id=face_id)
        self.staged_portraits[face_id] = Path(src_dir)
        return info

    def revert_person(self, pid: str) -> None:
        """Revert a single person row to baseline state."""
        row = self.find_person_row(pid)
        if row is None or pid not in self._base_person_map:
            raise ValueError("仅可还原基线中已存在的角色")
        row.values = copy.deepcopy(self._base_person_map[pid])
        self._edit_seq += 1
        mpid = str(row.values.get("名前", ""))
        if mpid and mpid in self._base_msgs["person"]:
            self.set_msg_text("person", mpid, self._base_msgs["person"][mpid])

    def delete_added_person(self, pid: str) -> None:
        if pid in self._van_person_map:
            raise ValueError("原版自带角色不可删除，请使用还原功能")
        ptbl = self.person_table()
        for i, r in enumerate(ptbl.rows):
            if r.key == pid:
                ptbl.rows.pop(i)
                for j, rr in enumerate(ptbl.rows):
                    rr.idx = j
                self.dirty_bins["person"] = True
                self._edit_seq += 1
                return
        raise KeyError(f"未找到角色: {pid}")

    # ------------------------------------------------------------------
    # Save / Project Export / RomFS Export / 3-Way Merge
    # ------------------------------------------------------------------

    def _validate_target_skill_refs(
        self,
        candidate_bins: dict[str, gb.BinFile],
        target_sk_bf: gb.BinFile | None,
        *,
        action_label: str,
    ) -> set[str]:
        """Validate Person/Growth/Costume known skill refs against target Skill.bin."""
        self._absorb_live_skill_keys()
        if target_sk_bf is None or target_sk_bf.table("スキル") is None:
            return set()
        import skill_config as skc

        t_sk_keys = {r.key for r in target_sk_bf.table("スキル").rows if r.key}
        known_sk_keys = set(self._known_skill_keys)
        for rel in ("Person.bin", "Growth.bin", "Costume.bin"):
            bf = candidate_bins.get(rel)
            if bf is None:
                continue
            cur_refs = skc.extract_bin_skill_refs(bf, rel)
            missing_refs = sorted((cur_refs & known_sk_keys) - t_sk_keys)
            if missing_refs:
                raise ValueError(
                    f"无法{action_label} {rel}：引用的特技 {', '.join(missing_refs[:5])} "
                    "在目标 Skill.bin 中不存在（请先保存或导出对应特技，或确认未被其他会话删除）"
                )
        return t_sk_keys

    def _vanilla_file_inodes(self) -> set[tuple[int, int]]:
        inodes: set[tuple[int, int]] = set()
        for root in (self.van_gd, self.van_root / "CNzh", self.van_root / "Msg" / "CNzh"):
            if root is None or not root.is_dir():
                continue
            for p in root.rglob("*"):
                if p.is_file():
                    try:
                        st = p.stat()
                        inodes.add((st.st_dev, st.st_ino))
                    except OSError:
                        pass
        return inodes

    def _ensure_not_vanilla(self, target: Path, label: str, van_inodes: set[tuple[int, int]]) -> None:
        res = target.resolve()
        for van_dir in (self.van_gd.resolve(), self.van_root.resolve()):
            if res == van_dir or (van_dir in res.parents and res.parent == van_dir):
                raise ValueError(f"拒绝写入原版目录 ({label}): {target}")
        if target.exists():
            st = target.stat()
            if (st.st_dev, st.st_ino) in van_inodes:
                raise ValueError(f"目标文件与原版基线硬链接冲突 ({label}): {target}")

    def save_to_mod_dir(self, target_data_root: Path | None = None) -> dict[str, Any]:
        """Atomically save edited GameData/Msg/UI assets back to mod directory (syncing G0 metadata strictly)."""
        raw_target = target_data_root or self.mod_data_root
        if raw_target is None:
            raise ValueError("未加载可写 Mod 目录，请使用「导出 romfs/ Mod…」")

        van_inodes = self._vanilla_file_inodes()
        data_root = mp.resolve_mod_data_root(Path(raw_target))
        staged: list[tuple[Path, bytes]] = []
        updated_files: list[str] = []

        new_hashes: dict[str, tuple[bytes, int, int]] = {}
        expected_base_hashes: dict[str, bytes] = {}
        expected_paths: dict[str, tuple[str, str]] = {}

        pack_root: Path | None = None
        if data_root.name.lower() == "g0-data":
            pack_root = data_root.parent
        elif (data_root / "g0-data").is_dir():
            pack_root = data_root
            data_root = data_root / "g0-data"
        elif (data_root / "resources.bin").is_file() or (data_root.parent / "resource-manifest.json").is_file():
            pack_root = data_root.parent
        elif (data_root / "resource-manifest.json").is_file():
            pack_root = data_root

        gd_dir = mp._find_child_dir_ci(data_root, "GameData") or (data_root / "GameData")
        if pack_root is None and gd_dir.is_dir() and any(gd_dir.rglob("*.plan")):
            pack_root = data_root.parent

        res_bin = data_root / "resources.bin"
        if pack_root is not None and not res_bin.is_file():
            raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin，已中止保存以避免索引失配: {res_bin}")

        same_mod_root = (
            self.mod_data_root is not None
            and mp.resolve_mod_data_root(self.mod_data_root).resolve() == data_root.resolve()
        )

        with mp.project_export_lock(data_root):
            saved_skill_keys: set[str] | None = None
            check_bins = {
                rel: self.cur_bins[slot]
                for slot, rel in (("person", "Person.bin"), ("growth", "Growth.bin"), ("costume", "Costume.bin"))
                if self.dirty_bins[slot]
            }
            if check_bins:
                disk_skill_p = gd_dir / "Skill.bin"
                target_sk_bf = (
                    gb.read_bin(disk_skill_p)
                    if disk_skill_p.is_file()
                    else (gb.read_bin(self.van_gd / "Skill.bin") if (self.van_gd / "Skill.bin").is_file() else None)
                )
                saved_skill_keys = self._validate_target_skill_refs(
                    check_bins,
                    target_sk_bf,
                    action_label="保存",
                )

            for slot, rel in self._bin_specs.items():
                if not self.dirty_bins[slot]:
                    continue
                dest = gd_dir / rel
                blob = gb.write_bin(self.cur_bins[slot])
                staged.append((dest, blob))
                updated_files.append(str(dest))

                vpath = f"GameData/{rel}"
                if pack_root is not None:
                    van_path = self.van_gd / rel
                    if not van_path.is_file():
                        raise FileNotFoundError(f"缺少原版基线文件，无法生成 G0 增量计划: {van_path}")
                    van_bytes = van_path.read_bytes()
                    plan = g0_plan.plan_table(van_bytes, blob)
                    p_bytes = g0_plan.encode_table_plan(plan)
                    p_dest = dest.with_name(dest.name + ".plan")
                    staged.append((p_dest, p_bytes))
                    expected_base_hashes[vpath] = hashlib.sha256(van_bytes).digest()
                    new_hashes[vpath] = (hashlib.sha256(blob).digest(), len(blob), len(p_bytes))
                    expected_paths[vpath] = (
                        dest.relative_to(pack_root).as_posix(),
                        p_dest.relative_to(pack_root).as_posix(),
                    )

            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                if not self.dirty_msgs[mkey] or self.msg_docs[mkey] is None:
                    continue
                import zstandard
                raw_msbt = self.msg_docs[mkey].to_bytes()
                zblob = zstandard.ZstdCompressor(level=19).compress(raw_msbt)
                dest = data_root / "Msg" / "CNzh" / fname
                staged.append((dest, zblob))
                updated_files.append(str(dest))
                vpath = f"Msg/CNzh/{fname}"
                if pack_root is not None:
                    van_mp = self.van_msg_paths[mkey]
                    if not van_mp or not van_mp.is_file():
                        raise FileNotFoundError(f"缺少原版 CNzh/{fname}，无法生成 G0 文本增量计划")
                    van_raw = zstandard.ZstdDecompressor().decompress(van_mp.read_bytes())
                    mplan = g0_plan.encode_message_plan(g0_plan.plan_message(van_raw, raw_msbt))
                    p_dest = dest.with_name(dest.name + ".plan")
                    staged.append((p_dest, mplan))
                    expected_base_hashes[vpath] = hashlib.sha256(van_raw).digest()
                    new_hashes[vpath] = (hashlib.sha256(zblob).digest(), len(zblob), len(mplan))
                    expected_paths[vpath] = (
                        dest.relative_to(pack_root).as_posix(),
                        p_dest.relative_to(pack_root).as_posix(),
                    )

            g0_synced = False
            if pack_root is not None and new_hashes:
                if not res_bin.is_file():
                    raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin: {res_bin}")
                res_out, matched = g0_plan.patch_resources_bin(
                    res_bin.read_bytes(),
                    {vp: h for vp, (h, _bl, _pl) in new_hashes.items()},
                    expected_base_hashes=expected_base_hashes,
                    expected_paths=expected_paths,
                )
                missing_res = sorted(set(new_hashes) - matched)
                if missing_res:
                    raise ValueError(
                        f"resources.bin 缺少对应条目，无法完成 G0 同步（请改用「导出 romfs/ Mod…」或「保存补丁工程…」）: "
                        f"{', '.join(missing_res)}"
                    )
                staged.append((res_bin, res_out))
                manifest_path = pack_root / "resource-manifest.json"
                if manifest_path.is_file():
                    man = json.loads(manifest_path.read_text(encoding="utf-8"))
                    files = man.get("files")
                    if not isinstance(files, list):
                        raise ValueError("resource-manifest.json 格式无效：缺少 files 列表")
                    matched_manifest: set[str] = set()
                    for ent in files:
                        vp = ent.get("path")
                        if vp in new_hashes:
                            exp_src, exp_plan = expected_paths[vp]
                            if "source" in ent and str(ent["source"]).replace("\\", "/") != exp_src:
                                raise ValueError(
                                    f"resource-manifest.json 源文件路径与写入目标不一致 ({vp})："
                                    f"清单={ent['source']!r}，实际={exp_src!r}"
                                )
                            if "plan" in ent and str(ent["plan"]).replace("\\", "/") != exp_plan:
                                raise ValueError(
                                    f"resource-manifest.json 计划路径与写入目标不一致 ({vp})："
                                    f"清单={ent['plan']!r}，实际={exp_plan!r}"
                                )
                            dig, bl, pl = new_hashes[vp]
                            ent["source_sha256"] = dig.hex()
                            if "bytes" in ent:
                                ent["bytes"] = bl
                            if "plan_bytes" in ent:
                                ent["plan_bytes"] = pl
                            matched_manifest.add(vp)
                    missing_manifest = sorted(set(new_hashes) - matched_manifest)
                    if missing_manifest:
                        raise ValueError(f"resource-manifest.json 缺少对应条目: {', '.join(missing_manifest)}")
                    staged.append((manifest_path, (json.dumps(man, ensure_ascii=False, indent=2) + "\n").encode("utf-8")))
                g0_synced = True

            # Stage Spine portrait files
            for face_id, src_dir in self.staged_portraits.items():
                info = ma.validate_spine_portrait_dir(src_dir, expected_face_id=face_id)
                out_dir = data_root / "UI" / "Face" / face_id
                for kind, src_p in info["files"].items():
                    raw = src_p.read_bytes()
                    if kind == "spdb":
                        dest = out_dir / f"{face_id}.spdb"
                        staged.append((dest, raw))
                    else:
                        dest = out_dir / f"{face_id}.{kind}.zst"
                        if src_p.name.endswith(".zst"):
                            staged.append((dest, raw))
                        else:
                            import zstandard
                            staged.append((dest, zstandard.ZstdCompressor(level=12).compress(raw)))
                    updated_files.append(str(dest))

            if not staged:
                return {"files": [], "g0_synced": False}

            for dest, _ in staged:
                self._ensure_not_vanilla(dest, "保存回 Mod 目录", van_inodes)

            tmp_paths: list[tuple[Path, Path]] = []
            backups: list[tuple[Path, Path | None]] = []
            replaced: list[tuple[Path, Path | None]] = []
            try:
                for dest, blob in staged:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
                    tmp_paths.append((dest, tp))
                    tp.write_bytes(blob)
                for dest, tp in tmp_paths:
                    bak = ic._backup_file(dest)
                    backups.append((dest, bak))
                    os.replace(tp, dest)
                    replaced.append((dest, bak))
            except Exception:
                for _d, tp in tmp_paths:
                    tp.unlink(missing_ok=True)
                for dest, bak in reversed(replaced):
                    if bak is not None and bak.is_file():
                        shutil.copy2(bak, dest)
                    else:
                        dest.unlink(missing_ok=True)
                for _d, bak in reversed(backups):
                    if bak is not None and bak.is_file():
                        bak.unlink(missing_ok=True)
                raise

            if same_mod_root:
                self.mod_gd = gd_dir
            if saved_skill_keys is not None:
                self._known_skill_keys |= saved_skill_keys
            self._commit_in_memory_baseline()
            return {"files": updated_files, "g0_synced": g0_synced}

    def export_romfs(self, out_romfs_dir: Path) -> dict[str, int]:
        """Export modified character bins, MSBT texts, and Spine portraits as a playable `romfs/` folder."""
        out_romfs_dir = Path(out_romfs_dir)
        van_inodes = self._vanilla_file_inodes()
        counts = {"gamedata": 0, "msg": 0, "assets": 0}
        writes: list[tuple[Path, bytes]] = []

        with mp.project_export_lock(out_romfs_dir):
            check_bins: dict[str, gb.BinFile] = {}
            for slot, rel in self._bin_specs.items():
                if self.dirty_bins[slot] or gb.diff_bins(self.van_bins[slot], self.cur_bins[slot])["tables"]:
                    dest = out_romfs_dir / "GameData" / rel
                    writes.append((dest, gb.write_bin(self.cur_bins[slot])))
                    counts["gamedata"] += 1
                    if slot in ("person", "growth", "costume"):
                        check_bins[rel] = self.cur_bins[slot]

            if check_bins:
                rom_gd = mp._find_child_dir_ci(out_romfs_dir, "GameData") or (out_romfs_dir / "GameData")
                disk_skill_p = rom_gd / "Skill.bin"
                target_sk_bf = (
                    gb.read_bin(disk_skill_p)
                    if disk_skill_p.is_file()
                    else (gb.read_bin(self.van_gd / "Skill.bin") if (self.van_gd / "Skill.bin").is_file() else None)
                )
                self._validate_target_skill_refs(check_bins, target_sk_bf, action_label="导出 romfs")

            import zstandard
            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                doc = self.msg_docs[mkey]
                if doc is None:
                    continue
                if self.dirty_msgs[mkey] or doc.get_texts() != self._van_msgs[mkey]:
                    dest = out_romfs_dir / "Msg" / "CNzh" / fname
                    writes.append((dest, zstandard.ZstdCompressor(level=19).compress(doc.to_bytes())))
                    counts["msg"] += 1

            all_portraits = {**self.existing_mod_portraits, **self.staged_portraits}
            for face_id, src_dir in all_portraits.items():
                info = ma.validate_spine_portrait_dir(src_dir, expected_face_id=face_id)
                out_dir = out_romfs_dir / "UI" / "Face" / face_id
                for kind, src_p in info["files"].items():
                    raw = src_p.read_bytes()
                    if kind == "spdb":
                        writes.append((out_dir / f"{face_id}.spdb", raw))
                    else:
                        blob = raw if src_p.name.endswith(".zst") else zstandard.ZstdCompressor(level=12).compress(raw)
                        writes.append((out_dir / f"{face_id}.{kind}.zst", blob))
                    counts["assets"] += 1

            for dest, _ in writes:
                self._ensure_not_vanilla(dest, "导出 romfs", van_inodes)
            mp.atomic_commit_files(writes, [])
            return counts

    def export_project(self, project_dir: Path, *, name: str | None = None) -> dict[str, Any]:
        """Export modified character diffs + Spine assets incrementally into a `mod_project` directory."""
        project_dir = Path(project_dir)
        project_dir.mkdir(parents=True, exist_ok=True)
        proj_fs_id = ic.ItemConfigSession._dir_fs_id(project_dir)
        van_inodes = self._vanilla_file_inodes()

        with self._export_lock, mp.project_export_lock(project_dir):
            manifest_path = project_dir / "mod.json"
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)

            snap = self._exported_project_snapshots.get(proj_fs_id)

            writes: list[tuple[Path, bytes]] = []
            unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}
            gd_patches = list(existing.get("gamedata_patches", []))
            msg_patches = list(existing.get("msg_patches", []))
            candidate_skill_check_bins: dict[str, gb.BinFile] = {}

            for slot, rel in self._bin_specs.items():
                cur_bf = self.cur_bins[slot]
                dest = project_dir / "patches" / "gamedata" / f"{rel}.patch.json"
                disk_raw = dest.read_bytes() if dest.is_file() else None
                disk_bf: gb.BinFile | None = None
                if disk_raw is not None:
                    disk_patch = json.loads(disk_raw.decode("utf-8"))
                    disk_bf = mp.apply_bin_patch(self.van_bins[slot], disk_patch)

                if snap is not None:
                    prev_bf = snap["bins"][slot]
                elif disk_bf is not None:
                    prev_bf = ma.reconcile_first_export_bin_baseline(
                        self.van_bins[slot], disk_bf, self.base_bins[slot],
                    )
                else:
                    prev_bf = self.van_bins[slot]

                if not gb.diff_bins(prev_bf, cur_bf).get("tables"):
                    continue
                expected_originals[dest] = disk_raw
                if disk_bf is not None:
                    merged_bytes, m_info = ma.merge_bin_three_way(prev_bf, disk_bf, cur_bf)
                    if m_info.get("conflicts"):
                        raise ValueError(f"导出补丁冲突 ({rel}): {m_info['conflicts'][:3]}")
                    merged_bf = gb.read_bin(merged_bytes)
                else:
                    merged_bf = cur_bf

                g_dups = ma.validate_growth_list_categories(merged_bf)
                if g_dups:
                    desc = "；".join(f"{d['group']} ({d['row']} x{d['count']})" for d in g_dups[:5])
                    raise ValueError(f"导出成长表校验失败 ({rel})，分组存在重复类别: {desc}")

                final_patch = mp.build_bin_patch(self.van_bins[slot], merged_bf)
                if final_patch.get("tables"):
                    writes.append((dest, json.dumps(final_patch, ensure_ascii=False, indent=2).encode("utf-8")))
                    if rel not in gd_patches:
                        gd_patches.append(rel)
                    if slot in ("person", "growth", "costume"):
                        candidate_skill_check_bins[rel] = merged_bf
                else:
                    if disk_raw is not None:
                        unlinks.append(dest)
                    gd_patches = [p for p in gd_patches if p != rel]

            if candidate_skill_check_bins:
                target_sk_bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, "Skill.bin")
                self._validate_target_skill_refs(
                    candidate_skill_check_bins,
                    target_sk_bf,
                    action_label="导出补丁工程",
                )

            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                doc = self.msg_docs[mkey]
                if doc is None:
                    continue
                cur_t, cur_a, cur_s = msbt.read_doc_arg_data(doc, replace_tilde=True)
                dest = project_dir / "patches" / "msg" / "CNzh" / f"{fname}.json"
                disk_raw = dest.read_bytes() if dest.is_file() else None
                van_t = self._van_msgs[mkey]
                van_a = self._van_arg_labels[mkey]
                van_s = self._van_arg_segments[mkey]

                disk_t = dict(van_t)
                disk_a = set(van_a)
                disk_s: dict[str, list[str | int]] = copy.deepcopy(van_s)
                is_template_patch = False
                tpl_rel: str | None = None
                if disk_raw is not None:
                    d_obj = json.loads(disk_raw.decode("utf-8"))
                    if isinstance(d_obj, dict):
                        if isinstance(d_obj.get("template"), str):
                            is_template_patch = True
                            tpl_rel = str(d_obj["template"])
                        van_doc = self._van_msg_docs.get(mkey)
                        if is_template_patch or van_doc is not None:
                            disk_doc = mp.load_msg_patch_doc(
                                d_obj,
                                lang="CNzh",
                                fname=fname,
                                vanilla_root=self.van_root,
                                project_dir=project_dir,
                                base_van_doc=van_doc,
                            )
                            disk_t, disk_a, disk_s = msbt.read_doc_arg_data(disk_doc, replace_tilde=True)

                def _msg_sig(k: str, tm: dict[str, str], aset: set[str], smap: dict[str, list[str | int]]) -> tuple[Any, ...] | None:
                    if k not in tm:
                        return None
                    return (tm[k], k in aset, smap.get(k))

                if snap is not None:
                    psnap = snap["msgs"][mkey]
                    prev_t = psnap["texts"]
                    prev_a = psnap["arg_labels"]
                    prev_s = psnap["arg_segments"]
                else:
                    base_t = self._base_msgs[mkey]
                    base_a = self._base_arg_labels[mkey]
                    base_s = self._base_arg_segments[mkey]
                    prev_t = {}
                    prev_a = set()
                    prev_s = {}
                    for k in set(van_t) | set(base_t) | set(disk_t):
                        if disk_raw is not None and _msg_sig(k, disk_t, disk_a, disk_s) == _msg_sig(k, base_t, base_a, base_s):
                            st, sa, ss = base_t, base_a, base_s
                        else:
                            st, sa, ss = van_t, van_a, van_s
                        if k in st:
                            prev_t[k] = st[k]
                            if k in sa:
                                prev_a.add(k)
                                if k in ss:
                                    prev_s[k] = copy.deepcopy(ss[k])

                if all(
                    _msg_sig(k, prev_t, prev_a, prev_s) == _msg_sig(k, cur_t, cur_a, cur_s)
                    for k in (set(prev_t) | set(cur_t))
                ):
                    continue
                expected_originals[dest] = disk_raw

                merged_t: dict[str, str] = {}
                merged_a: set[str] = set()
                merged_s: dict[str, list[str | int]] = {}
                msg_conflicts: list[str] = []
                for k in sorted(set(prev_t) | set(disk_t) | set(cur_t)):
                    bsig = _msg_sig(k, prev_t, prev_a, prev_s)
                    isig = _msg_sig(k, disk_t, disk_a, disk_s)
                    osig = _msg_sig(k, cur_t, cur_a, cur_s)
                    if osig == bsig:
                        chosen = (disk_t, disk_a, disk_s) if isig is not None else None
                    elif isig == bsig or isig == osig:
                        chosen = (cur_t, cur_a, cur_s) if osig is not None else None
                    else:
                        msg_conflicts.append(k)
                        continue
                    if chosen is not None:
                        st, sa, ss = chosen
                        merged_t[k] = st[k]
                        if k in sa:
                            merged_a.add(k)
                            if k in ss:
                                merged_s[k] = copy.deepcopy(ss[k])
                if msg_conflicts:
                    raise ValueError(f"导出文本补丁冲突 ({fname}): {', '.join(msg_conflicts[:5])}")

                mrel = f"CNzh/{fname}"
                if is_template_patch:
                    assert tpl_rel is not None
                    tpl_arg_labels = sorted(k for k in merged_t if k in merged_a)
                    payload: dict[str, Any] | None = {
                        "template": tpl_rel,
                        "arg_labels": tpl_arg_labels,
                        "arg_segments": {
                            k: merged_s[k] for k in tpl_arg_labels if k in merged_s
                        },
                        "texts": merged_t,
                    }
                else:
                    payload = msbt.build_arg_diff_patch(van_t, van_a, van_s, merged_t, merged_a, merged_s)
                if payload is not None:
                    writes.append((dest, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")))
                    if mrel not in msg_patches:
                        msg_patches.append(mrel)
                else:
                    if disk_raw is not None:
                        unlinks.append(dest)
                    msg_patches = [p for p in msg_patches if p != mrel]

            import zstandard
            assets_root = project_dir / "assets" / "romfs"
            existing_assets: set[str] = set()
            if assets_root.is_dir():
                for src in assets_root.rglob("*"):
                    if src.is_file() and not mp.is_macos_metadata(src.name):
                        existing_assets.add(src.relative_to(assets_root).as_posix())

            all_portraits = {**self.existing_mod_portraits, **self.staged_portraits}
            for face_id, src_dir in all_portraits.items():
                info = ma.validate_spine_portrait_dir(src_dir, expected_face_id=face_id)
                for kind, src_p in info["files"].items():
                    raw = src_p.read_bytes()
                    if kind == "spdb":
                        rel_a = f"UI/Face/{face_id}/{face_id}.spdb"
                        blob = raw
                    else:
                        rel_a = f"UI/Face/{face_id}/{face_id}.{kind}.zst"
                        blob = raw if src_p.name.endswith(".zst") else zstandard.ZstdCompressor(level=12).compress(raw)
                    writes.append((assets_root / rel_a, blob))
                    existing_assets.add(rel_a)

            asset_files = sorted(existing_assets)
            manifest = dict(existing)
            manifest["schema"] = existing.get("schema", 1)
            manifest["name"] = name or existing.get("name", "custom-character-mod")
            manifest["gamedata_patches"] = sorted(gd_patches)
            manifest["terrain_patches"] = existing.get("terrain_patches", [])
            manifest["msg_patches"] = sorted(msg_patches)
            manifest["asset_files"] = asset_files
            manifest["asset_files_count"] = len(asset_files)
            writes.append((manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))

            for dest, _blob in writes:
                self._ensure_not_vanilla(dest, "导出补丁工程", van_inodes)
            for dest in unlinks:
                self._ensure_not_vanilla(dest, "导出补丁工程", van_inodes)

            mp.atomic_commit_files(writes, unlinks, expected_originals=expected_originals)

            msg_snaps: dict[str, dict[str, Any]] = {}
            for mk in ("person", "roster"):
                if self.msg_docs[mk] is not None:
                    mt, ma_l, ms = msbt.read_doc_arg_data(self.msg_docs[mk], replace_tilde=True)
                else:
                    mt = dict(self._base_msgs[mk])
                    ma_l = set(self._base_arg_labels[mk])
                    ms = copy.deepcopy(self._base_arg_segments[mk])
                msg_snaps[mk] = {"texts": mt, "arg_labels": ma_l, "arg_segments": ms}
            self._exported_project_snapshots[proj_fs_id] = {
                "bins": {s: copy.deepcopy(self.cur_bins[s]) for s in self._bin_specs},
                "msgs": msg_snaps,
            }
            return manifest

    @staticmethod
    def _paths_overlap(a: Path, b: Path) -> bool:
        ra = a.resolve()
        rb = b.resolve()
        return ra == rb or ra in rb.parents or rb in ra.parents

    def merge_external_mod(self, other_mod_dir: Path, out_romfs_dir: Path) -> dict[str, Any]:
        """Three-way merge current session edits onto an external mod (`other_mod_dir`) into `out_romfs_dir`."""
        other_mod_path = Path(other_mod_dir)
        other_data_root = mp.resolve_mod_data_root(other_mod_path)
        other_gd = mp.resolve_mod_gamedata_dir(other_mod_path)
        out_romfs_dir = Path(out_romfs_dir)

        for label, protected in (
            ("第三方输入 Mod", other_mod_path),
            ("第三方 Mod 数据目录", other_data_root),
            ("第三方 Mod GameData", other_gd),
            ("原版目录", self.van_root),
            ("原版 GameData", self.van_gd),
            ("当前已加载 Mod", self.mod_data_root),
            ("当前 Mod GameData", self.mod_gd),
        ):
            if protected is not None and self._paths_overlap(out_romfs_dir, protected):
                raise ValueError(f"输出目录不能与{label}相同或嵌套重叠: {out_romfs_dir}")

        van_inodes = self._vanilla_file_inodes()
        import tempfile
        with tempfile.TemporaryDirectory(prefix="fefw-person-merge-") as tmp:
            tmp_p = Path(tmp)
            ours_gd = tmp_p / "ours_gd"
            ours_gd.mkdir(parents=True, exist_ok=True)
            for slot, rel in self._bin_specs.items():
                if self.dirty_bins[slot] or gb.diff_bins(self.van_bins[slot], self.cur_bins[slot])["tables"]:
                    dest = ours_gd / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(gb.write_bin(self.cur_bins[slot]))

            stage_out = tmp_p / "stage_out"
            stage_out.mkdir(parents=True, exist_ok=True)
            rep = ma.merge_gamedata_dirs(self.van_gd, other_gd, ours_gd, stage_out / "GameData")

            # Merge CNzh Person & Roster MSBT via G0MP into stage_out
            import zstandard
            dctx = zstandard.ZstdDecompressor()
            cctx = zstandard.ZstdCompressor(level=19)
            msg_merged: list[str] = []
            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                doc = self.msg_docs[mkey]
                van_p = self.van_msg_paths[mkey]
                if doc is None or van_p is None:
                    continue
                van_raw = dctx.decompress(van_p.read_bytes())
                ours_raw = doc.to_bytes()
                other_p = self._find_msg_file(other_data_root, fname)
                inc_raw = dctx.decompress(other_p.read_bytes()) if other_p and other_p.is_file() else van_raw
                plan = g0_plan.plan_message(van_raw, ours_raw)
                if plan or other_p is not None:
                    merged_raw, m_info = g0_plan.merge_message(inc_raw, ours_raw, plan)
                    dest = stage_out / "Msg" / "CNzh" / fname
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(cctx.compress(merged_raw))
                    msg_merged.append(fname)
                    for lbl in m_info.get("conflicts", []):
                        rep["conflicts"].append({"file": f"Msg/CNzh/{fname}", "label": lbl, "reason": "both mods edited same MSBT key"})

            # Stage Spine portrait folders (other mod first, then ours on top)
            for src_map in (
                {p.name: p for p in (other_data_root / "UI" / "Face").iterdir() if p.is_dir()} if (other_data_root / "UI" / "Face").is_dir() else {},
                self.existing_mod_portraits,
                self.staged_portraits,
            ):
                for face_id, src_dir in src_map.items():
                    ma.stage_spine_portrait(src_dir, stage_out, face_id)

            # Commit all staged outputs atomically only after every step succeeded
            writes: list[tuple[Path, bytes]] = []
            for src_f in sorted(stage_out.rglob("*")):
                if src_f.is_file():
                    rel_p = src_f.relative_to(stage_out)
                    dest_p = out_romfs_dir / rel_p
                    self._ensure_not_vanilla(dest_p, "三路合并输出", van_inodes)
                    writes.append((dest_p, src_f.read_bytes()))
            mp.atomic_commit_files(writes, [])

        rep["msg_merged"] = msg_merged
        return rep

    def _commit_in_memory_baseline(self) -> None:
        for slot in self._bin_specs:
            self.base_bins[slot] = copy.deepcopy(self.cur_bins[slot])
            self.dirty_bins[slot] = False
        for mkey in ("person", "roster"):
            if self.msg_docs[mkey] is not None:
                bt, ba, bs = msbt.read_doc_arg_data(self.msg_docs[mkey], replace_tilde=True)
                self._base_msgs[mkey] = bt
                self._base_arg_labels[mkey] = ba
                self._base_arg_segments[mkey] = bs
            self.dirty_msgs[mkey] = False
        if self.mod_data_root is not None:
            for face_id in list(self.staged_portraits):
                self.existing_mod_portraits[face_id] = self.mod_data_root / "UI" / "Face" / face_id
        self.staged_portraits.clear()
        self._rebuild_baseline_caches()
        self._session_rev += 1
