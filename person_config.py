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
from pathlib import Path
import re
import threading
from typing import Any

import gamedata_bin as gb
import item_config as ic
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import msbt
from person_assets import PersonPortraitAssetMixin, SharedSpinePortraitError
from person_config_appearance import PersonAppearanceMixin
from person_config_growth import PersonGrowthMixin
from person_config_io import PersonExportIoMixin
from person_config_models import (
    AUTO_GROWTH_SKILL_BITS,
    GENDER_LABELS,
    GROWTH_LIST_CATEGORY_LABELS,
    GROWTH_LIST_DEFAULT_CATS,
    GROWTH_LIST_LEVELS,
    JOB_RANK_LABELS,
    PERSON_APT_KEYS,
    PERSON_APT_MOD_KEYS,
    PERSON_CAP_KEYS,
    PERSON_FILTER_CATEGORIES,
    PERSON_GROWTH_KEYS,
    PERSON_STAT_KEYS,
    PROFICIENCY_TYPE_LABELS,
    PersonRowStatus,
    abgr_u32_to_rgb_hex,
    abgr_u32_to_rgba,
    format_rgba_hex,
    growth_level_sort_key,
    growth_token_to_iid,
    growth_token_to_jid,
    iid_to_growth_token,
    jid_to_growth_token,
    parse_rgba_hex,
    rgba_to_abgr_u32,
)


class PersonConfigSession(
    PersonPortraitAssetMixin,
    PersonAppearanceMixin,
    PersonGrowthMixin,
    PersonExportIoMixin,
):
    """Editable multi-file session for Route B character mods."""

    def __init__(
        self,
        vanilla_root: Path,
        mod_dir: Path | None = None,
        *,
        romfs_root: Path | None = None,
        item_skill_session: ic.ItemConfigSession | None = None,
        job_session: Any | None = None,
    ) -> None:
        self.vanilla_root = Path(vanilla_root)
        self.van_gd = mp._find_vanilla_gamedata(self.vanilla_root)
        self.van_root = self.van_gd.parent if self.van_gd.name == "GameData" else self.vanilla_root

        self.mod_data_root: Path | None = None
        self.mod_gd: Path | None = None
        if mod_dir is not None:
            self.mod_data_root = mp.resolve_mod_data_root(Path(mod_dir))
            self.mod_gd = mp.resolve_mod_gamedata_dir(Path(mod_dir))
        self.romfs_root: Path | None = self._normalize_romfs_root(romfs_root)
        # Map newly forked FID -> original source FID (for Face*.arc preview fallback & export cloning)
        self.forked_fid_sources: dict[str, str] = {}

        self._session_rev = 0
        self._deleted_person_ids: set[str] = set()
        self._removed_person_rows: dict[str, gb.Row] = {}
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
        self._job_sess = job_session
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
        self.existing_mod_face_arcs: dict[str, Path] = {}
        self.last_project_export_report: dict[str, Any] = {"face_arcs": 0, "warnings": []}
        if self.mod_data_root is not None:
            face_root = self.mod_data_root / "UI" / "Face"
            if face_root.is_dir():
                for child in sorted(face_root.iterdir()):
                    if child.is_dir() and not child.name.startswith("."):
                        self.existing_mod_portraits[child.name] = child
            self._refresh_existing_mod_face_arcs()

        self._rebuild_baseline_caches()

    @staticmethod
    def _load_json_dict(path: Path) -> dict[str, Any]:
        return msb.load_json_dict(path)

    @staticmethod
    def _find_msg_file(root: Path | None, filename: str) -> Path | None:
        return msb.find_msg_file(root, filename)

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

    def attach_job_session(self, job_session: Any | None) -> None:
        self._job_sess = job_session
        self.refresh_job_references()

    def refresh_job_references(self) -> None:
        self._job_names = self._load_job_names()
        self._job_meta = self._load_job_meta()

    def _load_job_names(self) -> dict[str, str]:
        if self._job_sess is not None:
            names, _meta = self._job_sess.job_meta_for_person_editor()
            return names
        out: dict[str, str] = {}
        for h_or_k, info in self._job_ids.items():
            if isinstance(info, dict):
                jid = info.get("jp") or info.get("id") or h_or_k
                nm = info.get("cn") or info.get("zh") or info.get("en") or jid
                out[str(jid)] = str(nm)
        van_jp = self._find_msg_file(self.van_root, "Job.msbt.zst")
        job_msgs = msbt.load_doc(str(van_jp)).get_texts(preserve_args=False) if van_jp else {}
        mod_jp = self._find_msg_file(self.mod_data_root, "Job.msbt.zst") if self.mod_data_root else None
        if mod_jp is not None:
            job_msgs.update(msbt.load_doc(str(mod_jp)).get_texts(preserve_args=False))
        jbin = (self.mod_gd / "Job.bin") if (self.mod_gd and (self.mod_gd / "Job.bin").is_file()) else (self.van_gd / "Job.bin")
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
        if self._job_sess is not None:
            _names, meta = self._job_sess.job_meta_for_person_editor()
            return meta
        meta: dict[str, dict[str, Any]] = {}
        jbin = (self.mod_gd / "Job.bin") if (self.mod_gd and (self.mod_gd / "Job.bin").is_file()) else (self.van_gd / "Job.bin")
        if jbin.is_file():
            tbl = gb.read_bin(jbin).table("兵種")
            if tbl is not None:
                rev_dm: dict[str, str] = {}
                for r in tbl.rows:
                    dm_ref = str(r.values.get("下馬先", "") or "")
                    if dm_ref:
                        rev_dm[dm_ref] = r.key
                for r in tbl.rows:
                    if not r.key:
                        continue
                    dm_ref = str(r.values.get("下馬先", "") or "")
                    meta[r.key] = {
                        "jid": r.key,
                        "name": self.job_name(r.key),
                        "rank": int(r.values.get("ランク", 0)),
                        "sex": int(r.values.get("性別", 0)),
                        "move_type": int(r.values.get("移動タイプ", 0)),
                        "mount": str(r.values.get("乗り物", "") or ""),
                        "is_dismount": (r.key in rev_dm) or r.key.endswith("下馬"),
                        "dismount_jid": dm_ref,
                    }
        for jid, info in meta.items():
            if not info["is_dismount"] and not info["dismount_jid"]:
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

    def validate_new_character_identifiers(
        self,
        new_pid: str,
        short_ident: str,
        *,
        allocate_serial: bool = False,
        clone_growth: bool = True,
        clone_profile: bool = True,
        clone_asset: bool = True,
    ) -> list[str]:
        """Validate PID, short identifier (ASCII for MSBT labels), and all auto-generated linked IDs."""
        errs = ma.check_pid_hash_collisions(self.cur_bins["person"], new_pid, require_ascii=True)
        if errs:
            return errs
        suffix = new_pid.removeprefix("PID_")
        short = short_ident.strip() or suffix
        if not re.fullmatch(r"[A-Za-z0-9_-]+", short):
            errs.append(
                f"短标识符 (識別子) 仅支持 ASCII 字母、数字、下划线和连字符（MSBT 标签需为 ASCII 编码）: {short!r}"
            )
            return errs

        new_mpid = f"MPID_{suffix}"
        if any(str(r.values.get("名前", "")) == new_mpid for r in self.person_table().rows):
            errs.append(f"生成的名称键已存在: {new_mpid}")
        elif (self.msg_docs.get("person") is not None and new_mpid in self.msg_docs["person"].labels
              and (new_pid not in self._removed_person_rows
                   or self._removed_person_rows[new_pid].values.get("名前") != new_mpid)):
            errs.append(f"生成的 Person.msbt 标签已存在: {new_mpid}")

        if allocate_serial:
            new_rid = f"RID_{suffix}"
            if any(r.key == new_rid for r in self.reliance_matrix_table().rows):
                errs.append(f"生成的支援关系标识已存在: {new_rid}")

        if clone_asset:
            aid_token = f"AID_{suffix}"
            fid_key = f"FID_{suffix}"
            if any(r.key == aid_token for r in self.asset_condset_table().rows):
                errs.append(f"生成的外观条件集已存在: {aid_token}")
            if any(r.key == fid_key for r in self.asset_appearance_table().rows):
                errs.append(f"生成的容姿标识已存在: {fid_key}")

        if clone_growth:
            new_lid = f"LID_{suffix}"
            new_glid = f"GLID_{suffix}"
            if any(g.name == new_lid for g in self.growth_learn_table().groups):
                errs.append(f"生成的技能习得组已存在: {new_lid}")
            if any(g.name == new_glid for g in self.growth_list_table().groups):
                errs.append(f"生成的成长列表组已存在: {new_glid}")

        if clone_profile:
            new_prfid = f"PRF_{suffix}"
            if any(r.key == new_prfid for r in self.profile_table().rows):
                errs.append(f"生成的档案标识已存在: {new_prfid}")
            roster_doc = self.msg_docs.get("roster")
            if roster_doc is not None:
                r_texts = roster_doc.get_texts()
                for lbl in (
                    f"MID_Roster_Position_{short}_001",
                    f"MID_Roster_Hobby_{short}_001",
                    f"MID_Roster_Like_{short}_001",
                    f"MID_Roster_Dislike_{short}_001",
                    f"MID_Roster_Career_{short}_001",
                ):
                    if lbl in r_texts:
                        errs.append(f"生成的 Roster.msbt 标签已存在: {lbl}")
                        break

        return errs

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
        allow_shared_spine_overwrite: bool = False,
        clone_growth: bool = True,
        clone_profile: bool = True,
        clone_asset: bool = True,
    ) -> dict[str, Any]:
        """Create a brand-new playable/NPC character by cloning a template Person + Route B linked records."""
        errs = self.validate_new_character_identifiers(
            new_pid,
            short_ident,
            allocate_serial=allocate_serial,
            clone_growth=clone_growth,
            clone_profile=clone_profile,
            clone_asset=clone_asset,
        )
        if errs:
            raise ValueError("；".join(errs))

        tpl_row = self.find_person_row(template_pid)
        if tpl_row is None:
            raise KeyError(f"找不到模板角色: {template_pid}")

        short = short_ident.strip() or new_pid.removeprefix("PID_")
        suffix = new_pid.removeprefix("PID_")
        new_mpid = f"MPID_{suffix}"

        if allocate_serial:
            slots = ma.available_serial_slots(self.cur_bins["person"])
            if not slots:
                raise ValueError("Person.通し番号 已无可用空位")
        else:
            slots = []

        # Pre-validate Spine portrait directory & shared-prefix guard BEFORE mutating any table/session state
        tpl_asset = self.linked_asset_summary(template_pid) if clone_asset else {}
        chosen_voice = (
            voice_id if voice_id is not None else (tpl_asset.get("voice") or "Kai0")
        ) if clone_asset else ""
        chosen_face = ""
        spine_stage_id = ""
        spine_src_path: Path | None = None
        if clone_asset:
            if spine_dir is not None:
                spine_src_path = Path(spine_dir)
                detected_face = self.detect_spine_dir_face_id(spine_src_path)
                raw_face = (face_id or "").strip()
                if not raw_face:
                    chosen_face = detected_face
                    spine_stage_id = detected_face
                elif raw_face == detected_face or raw_face.startswith(f"{detected_face}_"):
                    chosen_face = raw_face
                    spine_stage_id = detected_face
                else:
                    chosen_face = raw_face
                    spine_stage_id = raw_face
                if not spine_stage_id:
                    raise ValueError("无法确定 Spine 立绘目录前缀名")
                ma.validate_spine_portrait_dir(spine_src_path, expected_face_id=spine_stage_id)
                sharers = self.find_persons_using_face_prefix(spine_stage_id)
                if sharers and not allow_shared_spine_overwrite:
                    raise SharedSpinePortraitError(spine_stage_id, sharers)
            else:
                chosen_face = (face_id if face_id is not None else (tpl_asset.get("face_id") or f"{suffix}Port")).strip()

        # Transactional snapshot: roll back all bins, MSBT docs, dirty flags, staged portraits on any failure
        snap_bins = {k: copy.deepcopy(v) for k, v in self.cur_bins.items()}
        snap_dirty_bins = dict(self.dirty_bins)
        snap_dirty_msgs = dict(self.dirty_msgs)
        snap_msg_docs = {k: copy.deepcopy(v) for k, v in self.msg_docs.items()}
        snap_staged = dict(self.staged_portraits)
        snap_forked = dict(self.forked_fid_sources)
        snap_edit_seq = self._edit_seq

        try:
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

                src_fid = str(tpl_asset.get("fid_key") or "").strip()
                if src_fid and src_fid != fid_key:
                    self.forked_fid_sources[fid_key] = self.forked_fid_sources.get(src_fid, src_fid)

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
                if not new_rule.values.get("体モデル") and tpl_asset["body_model"]:
                    new_rule.values["体モデル"] = tpl_asset["body_model"]
                rtbl.rows.append(new_rule)
                self.dirty_bins["asset"] = True

                if spine_src_path is not None and spine_stage_id:
                    self.staged_portraits[spine_stage_id] = spine_src_path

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

            # Verify modified MSBT documents can serialize cleanly before committing transaction
            if self.msg_docs.get("person") is not None:
                self.msg_docs["person"].to_bytes()
            if clone_profile and self.msg_docs.get("roster") is not None:
                self.msg_docs["roster"].to_bytes()
        except Exception:
            self.cur_bins = snap_bins
            self.dirty_bins = snap_dirty_bins
            self.dirty_msgs = snap_dirty_msgs
            self.msg_docs = snap_msg_docs
            self.staged_portraits = snap_staged
            self.forked_fid_sources = snap_forked
            self._edit_seq = snap_edit_seq
            self._fid_map_cache = None
            raise

        self._deleted_person_ids.discard(new_pid)
        self._removed_person_rows.pop(new_pid, None)
        return {
            "pid": new_pid,
            "mpid": new_mpid,
            "serial": assigned_serial,
            "rid": new_rid,
            "row_index": new_row.idx,
        }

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

    def find_shared_person_text_users(self, label, field="名前"):
        return tuple(r.key for r in self.person_table().rows if label and r.values.get(field) == label)

    def fork_person_text_label(self, pid, field="名前", *, initial_text=None):
        from mod_ref_guard import fork_text
        label = fork_text(self.person_table().rows, self.msg_docs.get("person"), pid, field, initial_text, "MPID_")
        self.dirty_bins["person"] = self.dirty_msgs["person"] = True
        self._edit_seq += 1
        self._session_rev += 1
        return label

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
        profile_changed = False
        for k, coerced in coerced_updates.items():
            if prf.values.get(k) != coerced:
                prf.values[k] = coerced
                self.dirty_bins["profile"] = True
                profile_changed = True
        if profile_changed:
            self._edit_seq += 1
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
        self._edit_seq += 1

    def remove_costume_restriction(self, row_index: int) -> None:
        ctbl = self.costume_table()
        if 0 <= row_index < len(ctbl.rows):
            ctbl.rows.pop(row_index)
            for i, r in enumerate(ctbl.rows):
                r.idx = i
            self.dirty_bins["costume"] = True
            self._edit_seq += 1

    def revert_person(self, pid: str) -> None:
        """Revert a single person row to baseline state."""
        row = self.find_person_row(pid)
        if row is None or pid not in self._base_person_map:
            raise ValueError("仅可还原基线中已存在的角色")
        row.values = copy.deepcopy(self._base_person_map[pid])
        self._deleted_person_ids.discard(pid)
        self.dirty_bins["person"] = True
        self._edit_seq += 1
        mpid = str(row.values.get("名前", ""))
        if mpid and mpid in self._base_msgs["person"]:
            self.set_msg_text("person", mpid, self._base_msgs["person"][mpid])

    def restore_deleted_person(self, pid: str) -> None:
        if self.find_person_row(pid) or pid not in self._removed_person_rows:
            raise ValueError("没有可恢复的已删除角色")
        rows = self.person_table().rows
        row = self._removed_person_rows.pop(pid)
        rows.insert(row.idx, row)
        for i, current in enumerate(rows):
            current.idx = i
        self._deleted_person_ids.discard(pid)
        self.dirty_bins["person"] = True
        self._edit_seq += 1

    def delete_added_person(self, pid: str, *, ref_snapshot=None, allow_readonly_refs=False) -> None:
        if pid in self._van_person_map:
            raise ValueError("原版自带角色不可删除，请使用还原功能")
        ptbl = self.person_table()
        for i, r in enumerate(ptbl.rows):
            if r.key == pid:
                if ref_snapshot is not None:
                    from mod_ref_guard import check_delete_dependencies
                    check_delete_dependencies(ref_snapshot, pid).require_allowed(allow_readonly_refs)
                self._removed_person_rows[pid] = r
                self._deleted_person_ids.add(pid)
                ptbl.rows.pop(i)
                for j, rr in enumerate(ptbl.rows):
                    rr.idx = j
                self.dirty_bins["person"] = True
                self._edit_seq += 1
                return
        raise KeyError(f"未找到角色: {pid}")
