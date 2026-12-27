"""job_config.py - Job (兵種) editor session, field metadata, validation, and atomic export.

Manages `GameData/Job.bin` (tables: `兵種`, `支援効果`, `乗り物`) and `Msg/CNzh/Job.msbt.zst`
while keeping `Person.bin` / `Skill.bin` / `Item.bin` strictly read-only from this session
(cross-module edits delegate to their respective sessions to avoid split writes).

Phase 1 scope:
- Browse, filter, inspect, and edit existing Job rows (all 134 fields).
- Preserve all `ref` row pointers (`下級職`, `上級職`, `下馬先`), unknown fields, and unknown enums.
- Preserve non-bidirectional `下級職`/`上級職` links without forced synchronization.
- Label unverified semantics (stat groups #4/#6, `返還試験`, `不合格係数`, etc.) as inferred.
- Enforce G0 native-DLL compatibility gate, target-directory reference validation,
  vanilla/RomFS/G0 path protection, incremental patch project updates, repeat RomFS export
  cleanup/3-way merge, safe shared-MSBT undo/restore, and cached reverse-reference indexing.
"""
from __future__ import annotations

import copy
from pathlib import Path
import threading
from typing import Any

import gamedata_bin as gb
import mod_project as mp
import mod_session_base as msb
import msbt
from job_config_io import JobExportIoMixin
from job_config_models import (
    HERE,
    RANK_LABELS,
    SEX_LABELS,
    MOVE_TYPE_LABELS,
    SYSTEM_LABELS,
    DEPLOY_LABELS,
    AI_THINK_LABELS,
    REFUND_EXAM_LABELS,
    ENUM_TABLES,
    STAT_FIELDS,
    STAT_GROUPS,
    WEAPON_APTITUDE_FIELDS,
    MASTERY_RANK_LABELS,
    SHARED_CHOICE_NONE,
    SHARED_CHOICE_FIELDS,
    SKILL_ARRAY_FIELDS,
    REF_FIELDS,
    CC_PROGRESS_CONDITIONS,
    CC_ROUTE_CONDITIONS,
    _CC_STATIC_LABELS,
    SUPPORT_EMPTY_GROUP,
    SUPPORT_STAT_FIELDS,
    RIDE_KIND_LABELS,
    RIDE_SCALAR_FIELDS,
    RIDE_SKILL_ARRAY_FIELDS,
    RIDE_STAT_TIERS,
    SUPPORT_STAGE_LABELS,
    WEAPON_BONUS_BOUNDS,
    BATCH_PRESETS,
    SCALAR_TYPE_BOUNDS,
    INFERRED_FIELDS,
    _build_field_labels,
    FIELD_LABELS_ZH,
    format_enum_value,
    parse_enum_choice,
    decode_extra_bounds,
    _UNSET,
    _effective_int_bounds,
    _norm_val,
    _sha256_bytes,
    _dir_fs_id,
    _file_sha256_hex,
    _fnv1_64_low32,
    _coerce_job_field,
    _backup_file,
    _read_table_ids_cached,
    _read_msg_state,
    _copy_msg_state,
    _msg_entry_sig,
    _msg_states_equal,
    _write_edited_msbt_text,
    _unrepresentable_control_tag_keys,
    _copy_msg_entry,
    JobRowStatus,
)
from job_config_refs import JobRefsLinksMixin
from job_config_ride_support import JobRideSupportMixin


class JobConfigSession(JobRideSupportMixin, JobRefsLinksMixin, JobExportIoMixin):
    """In-memory editing session for `Job.bin` and `Job.msbt.zst`."""

    def __init__(
        self,
        van_root: Path,
        mod_root: Path | None = None,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        self.van_root = Path(van_root)
        self.van_gd = mp._find_vanilla_gamedata(self.van_root)
        self.van_base_root = self.van_gd.parent if self.van_gd.name == "GameData" else self.van_root
        self.mod_root = Path(mod_root) if mod_root else None
        self.mod_data_root = mp.resolve_mod_data_root(self.mod_root) if self.mod_root else None
        self.mod_gd = mp.resolve_mod_gamedata_dir(self.mod_root) if self.mod_root else None
        self._romfs_root: Path | None = None

        self._item_skill_session = item_skill_session
        self._person_session = person_session

        van_job_p = self.van_gd / "Job.bin"
        if not van_job_p.is_file():
            raise FileNotFoundError(f"缺少原版 Job.bin: {van_job_p}")
        self.van_job: gb.BinFile = gb.read_bin(van_job_p)
        mod_job_p = (self.mod_gd / "Job.bin") if (self.mod_gd and (self.mod_gd / "Job.bin").is_file()) else None
        self.base_job: gb.BinFile = gb.read_bin(mod_job_p) if mod_job_p is not None else copy.deepcopy(self.van_job)
        self.cur_job: gb.BinFile = copy.deepcopy(self.base_job)

        # Load Job.msbt.zst (vanilla, mod baseline, live working copy)
        self.van_msg_path: Path | None = self._find_msg_file(self.van_base_root, "Job.msbt.zst")
        if self.van_msg_path is None:
            self.van_msg_path = self._find_msg_file(HERE, "Job.msbt.zst")
        self.mod_msg_path: Path | None = (
            self._find_msg_file(self.mod_data_root, "Job.msbt.zst") if self.mod_data_root else None
        )
        self.van_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.van_msg_path)) if self.van_msg_path else None
        )
        self.base_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_msg_path))
            if self.mod_msg_path
            else (copy.deepcopy(self.van_msg_doc) if self.van_msg_doc is not None else None)
        )
        self.cur_msg_doc: msbt.MsbtDocument | None = (
            copy.deepcopy(self.base_msg_doc) if self.base_msg_doc is not None else None
        )

        # Load Ride.msbt.zst (read-only lookup, Mod priority over vanilla)
        van_ride_msg_p = self._find_msg_file(self.van_base_root, "Ride.msbt.zst")
        if van_ride_msg_p is None:
            van_ride_msg_p = self._find_msg_file(HERE, "Ride.msbt.zst")
        self._van_ride_msgs: dict[str, str] = msbt.read(str(van_ride_msg_p)) if van_ride_msg_p else {}
        mod_ride_msg_p = (
            self._find_msg_file(self.mod_data_root, "Ride.msbt.zst") if self.mod_data_root else None
        )
        self._mod_ride_msgs: dict[str, str] = msbt.read(str(mod_ride_msg_p)) if mod_ride_msg_p else {}

        # Static catalogs for Chinese names & ride metadata
        self._job_ids: dict[str, Any] = self._load_json_dict(HERE / "job_ids.json")
        self._cn_names: dict[str, Any] = self._load_json_dict(HERE / "chinese_names.json")
        self._ride_details_by_key: dict[str, dict[str, Any]] = msb.load_ride_details_catalog(
            HERE / "ride_details.json"
        )

        self.dirty_bin: bool = False
        self.dirty_msg: bool = False
        self._edit_seq: int = 0
        self._session_rev: int = 0
        self._statuses_cache_key: Any = None
        self._statuses_cache: list[JobRowStatus] = []
        self._cur_row_map_key: Any = None
        self._cur_row_map: dict[str, gb.Row] = {}

        # Track MSBT label ownership for safe shared-label undo/restore & orphan cleanup
        self._created_msg_labels: set[str] = set()
        self._edited_msg_labels: dict[str, set[str]] = {}

        # Export locks & per-destination snapshots for incremental project & repeat RomFS export
        self._export_lock = threading.Lock()
        self._exported_project_snapshots: dict[tuple[int, int], dict[str, Any]] = {}
        self._exported_romfs_snapshots: dict[tuple[int, int], dict[str, Any]] = {}

        # Session-level caches for companion tables and reverse-reference indices (P3)
        self._fallback_skills: dict[str, tuple[str, str]] | None = None
        self._fallback_items: dict[str, tuple[str, str]] | None = None
        self._fallback_persons: dict[str, str] | None = None
        self._companion_bin_cache: dict[str, gb.BinFile | None] = {}
        self._char_links_cache_key: Any = None
        self._char_links_index: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self._static_refs_cache_key: Any = None
        self._static_refs_by_token: dict[str, list[dict[str, str]]] = {}
        self._appearance_index_cache_key: Any = None
        self._appearance_index: dict[str, Any] | None = None
        self._skill_learn_cache_key: Any = None
        self._skill_learn_index: dict[str, Any] | None = None
        self._skill_lookup_cache_key: Any = None
        self._skill_row_by_sid: dict[str, gb.Row] = {}
        self._skill_name_cache: dict[str, str] = {}
        self._skill_help_cache: dict[str, str] = {}

        self._rebuild_baseline_maps()
        self._snapshot_dependency_baseline()

    def attach_companions(
        self,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        if item_skill_session is not None:
            self._item_skill_session = item_skill_session
            self._skill_lookup_cache_key = None
        if person_session is not None:
            self._person_session = person_session
            self._invalidate_ref_caches()

    def _invalidate_ref_caches(self) -> None:
        self._char_links_cache_key = None
        self._static_refs_cache_key = None
        self._appearance_index_cache_key = None
        self._skill_learn_cache_key = None
        self._skill_lookup_cache_key = None

    def set_romfs_root(self, path: Path | None) -> None:
        if path is None:
            self._romfs_root = None
            return
        p = Path(path)
        self._romfs_root = p.parent if p.name.lower() == "gamedata" else p

    @staticmethod
    def _load_json_dict(path: Path) -> dict[str, Any]:
        return msb.load_json_dict(path)

    @staticmethod
    def _find_msg_file(root: Path | None, fname: str) -> Path | None:
        return msb.find_msg_file(root, fname)

    def _rebuild_baseline_maps(self) -> None:
        vt = self.van_job.table("兵種")
        bt = self.base_job.table("兵種")
        assert vt is not None and bt is not None
        self._van_job_map: dict[str, gb.Row] = {r.key: r for r in vt.rows if r.key}
        self._base_job_map: dict[str, gb.Row] = {r.key: r for r in bt.rows if r.key}
        self._van_msg_state: dict[str, Any] = _read_msg_state(self.van_msg_doc)
        self._van_msg_texts: dict[str, str] = self._van_msg_state["texts"]
        self._van_arg_labels: set[str] = self._van_msg_state["arg_labels"]
        self._van_arg_segments: dict[str, list[str | int]] = self._van_msg_state["arg_segments"]
        self._base_msg_state: dict[str, Any] = _read_msg_state(self.base_msg_doc)
        self._base_msg_texts: dict[str, str] = self._base_msg_state["texts"]
        self._base_arg_labels: set[str] = self._base_msg_state["arg_labels"]
        self._base_arg_segments: dict[str, list[str | int]] = self._base_msg_state["arg_segments"]

    def _snapshot_dependency_baseline(self) -> None:
        """Capture an independent snapshot of valid Skill/Item/Person/MSBT IDs at load/save time."""
        van_s, van_i, van_p = self._resolve_target_ids_for_gamedata_dir(None)
        if self.mod_gd is not None and self.mod_gd.is_dir():
            mod_s, mod_i, mod_p = self._resolve_target_ids_for_gamedata_dir(self.mod_gd)
            self._baseline_skill_ids: frozenset[str] = frozenset((van_s or set()) | (mod_s or set()))
            self._baseline_item_ids: frozenset[str] = frozenset((van_i or set()) | (mod_i or set()))
            self._baseline_person_ids: frozenset[str] = frozenset((van_p or set()) | (mod_p or set()))
        else:
            self._baseline_skill_ids = frozenset(van_s or set())
            self._baseline_item_ids = frozenset(van_i or set())
            self._baseline_person_ids = frozenset(van_p or set())
        self._baseline_msg_keys: frozenset[str] = frozenset(
            set(self._van_msg_texts.keys()) | set(self._base_msg_texts.keys())
        )

    def _cur_msg_state(self) -> dict[str, Any]:
        return _read_msg_state(self.cur_msg_doc)

    def _cur_msg_texts(self) -> dict[str, str]:
        return self._cur_msg_state()["texts"]

    def _recompute_dirty_flags(self) -> None:
        self.dirty_bin = bool(gb.diff_bins(self.base_job, self.cur_job)["tables"])
        if self.base_msg_doc is None and self.cur_msg_doc is None:
            self.dirty_msg = False
        elif self.base_msg_doc is None or self.cur_msg_doc is None:
            self.dirty_msg = True
        else:
            self.dirty_msg = not _msg_states_equal(self._cur_msg_state(), self._base_msg_state)

    def has_unsaved_changes(self) -> bool:
        return self.dirty_bin or self.dirty_msg

    def unsaved_summary(self) -> list[str]:
        parts: list[str] = []
        if self.dirty_bin:
            diff = gb.diff_bins(self.base_job, self.cur_job)["tables"]
            jt_d = diff.get("兵種", {})
            n_mod = len(jt_d.get("modified", []))
            n_add = len(jt_d.get("added", []))
            st_d = diff.get("支援効果", {})
            st_groups = st_d.get("groups", {}) if isinstance(st_d, dict) else {}
            n_sup = len(st_groups)
            rt_d = diff.get("乗り物", {})
            n_ride = len(rt_d.get("modified", [])) + len(rt_d.get("added", []))
            sub: list[str] = []
            if n_mod:
                sub.append(f"{n_mod} 兵种修改")
            if n_add:
                sub.append(f"{n_add} 兵种新增")
            if n_sup:
                sub.append(f"{n_sup} 支援组")
            if n_ride:
                sub.append(f"{n_ride} 坐骑修改")
            if sub:
                parts.append(f"Job.bin ({' / '.join(sub)})")
            else:
                parts.append("Job.bin")
        if self.dirty_msg:
            parts.append("Job.msbt.zst")
        return parts

    def jobs_table(self) -> gb.Table:
        t = self.cur_job.table("兵種")
        assert t is not None
        return t

    def support_table(self) -> gb.Table | None:
        return self.cur_job.table("支援効果")

    def ride_table(self) -> gb.Table | None:
        return self.cur_job.table("乗り物")

    def field_defs(self) -> list[gb.FieldDef]:
        return list(self.jobs_table().fields)

    def field_def(self, uname: str) -> gb.FieldDef:
        for f in self.jobs_table().fields:
            if f.unique_name == uname:
                return f
        raise KeyError(f"兵種表中不存在字段: {uname}")

    def _ensure_cur_row_map(self) -> dict[str, gb.Row]:
        jt = self.jobs_table()
        key = (self._edit_seq, self._session_rev, len(jt.rows))
        if self._cur_row_map_key != key:
            self._cur_row_map = {r.key: r for r in jt.rows if r.key}
            self._cur_row_map_key = key
        return self._cur_row_map

    def find_job_row(self, jid: str) -> gb.Row | None:
        return self._ensure_cur_row_map().get(jid)

    def all_job_ids(self) -> list[str]:
        return [r.key for r in self.jobs_table().rows if r.key]

    def _dismount_reverse_map(self) -> dict[str, str]:
        rev: dict[str, str] = {}
        for r in self.jobs_table().rows:
            dm = str(r.values.get("下馬先", "") or "")
            if dm and dm not in rev:
                rev[dm] = r.key
        return rev

    def dismount_of(self, jid: str) -> tuple[str, bool]:
        """Return `(dismount_jid, is_explicit_ref)` for a job."""
        row = self.find_job_row(jid)
        if row is None:
            return "", False
        ref_dm = str(row.values.get("下馬先", "") or "")
        if ref_dm:
            return ref_dm, True
        if not jid.endswith("下馬"):
            cand = f"{jid}下馬"
            if self.find_job_row(cand) is not None:
                return cand, False
        return "", False

    def mounted_of(self, jid: str) -> str:
        rev = self._dismount_reverse_map()
        if jid in rev:
            return rev[jid]
        if jid.endswith("下馬"):
            cand = jid[:-2]
            if self.find_job_row(cand) is not None:
                return cand
        return ""

    def job_name(self, jid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        row = self.find_job_row(jid)
        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        if row is not None:
            mkey = str(row.values.get("名前", "") or "")
            if mkey and mkey in cur_msgs and cur_msgs[mkey]:
                return cur_msgs[mkey]
            if mkey and mkey in self._van_msg_texts and self._van_msg_texts[mkey]:
                return self._van_msg_texts[mkey]
        h_hex = f"{_fnv1_64_low32(jid):08x}"
        cn_cls = self._cn_names.get("classes", {})
        if isinstance(cn_cls, dict) and h_hex in cn_cls:
            return str(cn_cls[h_hex])
        cn_var = self._cn_names.get("class_variants", {})
        if isinstance(cn_var, dict) and h_hex in cn_var:
            return str(cn_var[h_hex])
        info = self._job_ids.get(h_hex) or self._job_ids.get(jid)
        if isinstance(info, dict):
            nm = info.get("cn") or info.get("zh") or info.get("en")
            if nm:
                return str(nm)
        return jid.removeprefix("JID_")

    def job_help(self, jid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        row = self.find_job_row(jid)
        if row is None:
            return ""
        hkey = str(row.values.get("ヘルプ", "") or "")
        if not hkey:
            return ""
        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        if hkey in cur_msgs:
            return cur_msgs[hkey]
        return self._van_msg_texts.get(hkey, "")

    def classify_job(self, row: gb.Row, rev_dismount: dict[str, str] | None = None) -> str:
        if row.key == "JID_無し":
            return "placeholder"
        rev = rev_dismount if rev_dismount is not None else self._dismount_reverse_map()
        if row.key in rev or row.key.endswith("下馬"):
            return "dismount"
        deploy = int(row.values.get("配備", 0))
        mexp = int(row.values.get("成長経験", 0))
        if deploy in (1, 2) or mexp > 0:
            return "playable"
        return "enemy"

    def _row_changed_fields(self, a: gb.Row | None, b: gb.Row) -> list[str]:
        if a is None:
            return list(b.values.keys())
        return [
            k for k in b.values
            if _norm_val(a.values.get(k)) != _norm_val(b.values.get(k))
        ]

    def job_status(
        self,
        jid: str,
        rev_dismount: dict[str, str] | None = None,
        *,
        _cur_msgs: dict[str, str] | None = None,
    ) -> JobRowStatus:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        rev = rev_dismount if rev_dismount is not None else self._dismount_reverse_map()
        cat = self.classify_job(row, rev)
        van_r = self._van_job_map.get(jid)
        base_r = self._base_job_map.get(jid)
        sess_ch = self._row_changed_fields(base_r, row)
        van_ch = self._row_changed_fields(van_r, row) if van_r is not None else list(row.values.keys())

        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        for tfield in ("名前", "ヘルプ"):
            lbl = str(row.values.get(tfield, "") or "")
            if lbl and cur_msgs.get(lbl, "") != self._base_msg_texts.get(lbl, ""):
                if f"MSBT:{tfield}" not in sess_ch:
                    sess_ch.append(f"MSBT:{tfield}")

        if sess_ch:
            origin = "session_modified"
        elif van_r is None:
            origin = "mod_added"
        else:
            has_msg_mod = any(
                (lbl := str(row.values.get(tf, "") or ""))
                and cur_msgs.get(lbl, "") != self._van_msg_texts.get(lbl, "")
                for tf in ("名前", "ヘルプ")
            )
            origin = "mod_modified" if (van_ch or has_msg_mod) else "vanilla"

        dm_jid, _explicit = self.dismount_of(jid)
        mt_jid = rev.get(jid, "") or (jid[:-2] if jid.endswith("下馬") and self.find_job_row(jid[:-2]) else "")
        mount_rid = str(row.values.get("乗り物", "") or "")
        move_total = int(row.values.get("移動", 0)) + int(row.values.get("移動#2", 0))
        return JobRowStatus(
            jid=jid,
            zh_name=self.job_name(jid, _cur_msgs=cur_msgs),
            rank=int(row.values.get("ランク", 0)),
            sex=int(row.values.get("性別", 0)),
            move_type=int(row.values.get("移動タイプ", 0)),
            move_total=move_total,
            mount_rid=mount_rid,
            mount_name=self.ride_name(mount_rid, _cur_msgs=cur_msgs),
            category=cat,
            origin_status=origin,
            changed_fields=tuple(van_ch),
            is_dismount=(cat == "dismount"),
            dismount_jid=dm_jid,
            mounted_jid=mt_jid,
        )

    def all_job_statuses(self) -> list[JobRowStatus]:
        key = (self._edit_seq, self._session_rev, id(self.cur_msg_doc))
        if self._statuses_cache_key == key:
            return list(self._statuses_cache)
        cur_msgs = self._cur_msg_texts()
        rev = self._dismount_reverse_map()
        statuses = [
            self.job_status(r.key, rev, _cur_msgs=cur_msgs)
            for r in self.jobs_table().rows
            if r.key
        ]
        self._statuses_cache = statuses
        self._statuses_cache_key = key
        return list(statuses)

    def job_meta_for_person_editor(self) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        """Provide live job names & metadata for unified PersonConfigSession linkage."""
        names: dict[str, str] = {}
        meta: dict[str, dict[str, Any]] = {}
        cur_msgs = self._cur_msg_texts()
        rev = self._dismount_reverse_map()
        for r in self.jobs_table().rows:
            if not r.key:
                continue
            nm = self.job_name(r.key, _cur_msgs=cur_msgs)
            dm_jid, _explicit = self.dismount_of(r.key)
            names[r.key] = nm
            meta[r.key] = {
                "jid": r.key,
                "name": nm,
                "rank": int(r.values.get("ランク", 0)),
                "sex": int(r.values.get("性別", 0)),
                "move_type": int(r.values.get("移動タイプ", 0)),
                "mount": str(r.values.get("乗り物", "") or ""),
                "is_dismount": (r.key in rev) or r.key.endswith("下馬"),
                "dismount_jid": dm_jid,
            }
        return names, meta

    def find_shared_text_users(self, label: str, field: str = "名前") -> list[str]:
        if not label:
            return []
        return [
            r.key for r in self.jobs_table().rows
            if str(r.values.get(field, "") or "") == label
        ]

    def _is_label_referenced(self, label: str) -> bool:
        if not label:
            return False
        for r in self.jobs_table().rows:
            if str(r.values.get("名前", "") or "") == label or str(r.values.get("ヘルプ", "") or "") == label:
                return True
        rt = self.ride_table()
        if rt is not None:
            for r in rt.rows:
                if str(r.values.get("名前", "") or "") == label or str(r.values.get("ヘルプ", "") or "") == label:
                    return True
        return False

    def _prune_orphan_created_labels(self) -> int:
        if self.cur_msg_doc is None or not self._created_msg_labels:
            return 0
        removed = 0
        for lbl in list(self._created_msg_labels):
            if not self._is_label_referenced(lbl):
                if lbl in self.cur_msg_doc.labels:
                    self.cur_msg_doc.remove_label(lbl)
                self._created_msg_labels.discard(lbl)
                self._edited_msg_labels.pop(lbl, None)
                removed += 1
        return removed

    def set_job_text(self, jid: str, field: str, text: str) -> str:
        if field not in ("名前", "ヘルプ"):
            raise ValueError(f"不支持文本字段: {field}")
        if self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法编辑文本")
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        label = str(row.values.get(field, "") or "").strip()
        if not label:
            label = self.fork_job_text_label(jid, field, initial_text=str(text))
            self._edited_msg_labels.setdefault(label, set()).add(jid)
            return label
        new_text = str(text)
        # No-op if text is unchanged (preserves raw arg tags / literal braces without re-encoding)
        if self._cur_msg_texts().get(label) == new_text and label in self.cur_msg_doc.labels:
            return label
        _write_edited_msbt_text(self.cur_msg_doc, label, new_text)
        self._edited_msg_labels.setdefault(label, set()).add(jid)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return label

    def fork_job_text_label(
        self,
        jid: str,
        field: str,
        new_label: str | None = None,
        *,
        initial_text: str | None = None,
    ) -> str:
        """Create an independent MSBT label for `jid`, preserving arg tags/raw blobs & pruning orphan labels."""
        if field not in ("名前", "ヘルプ"):
            raise ValueError(f"不支持文本字段: {field}")
        if self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法创建独立文本键")
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")

        old_label = str(row.values.get(field, "") or "")
        cur_state = self._cur_msg_state()
        old_text = cur_state["texts"].get(old_label, "") if old_label else ""
        old_blob = cur_state["raw_blobs"].get(old_label) if old_label else None
        if new_label:
            cand = new_label.strip()
            if not cand or not cand.isascii():
                raise ValueError(f"MSBT 文本键必须为非空 ASCII 字符串: {cand!r}")
            if cand in self.cur_msg_doc.labels:
                raise ValueError(f"MSBT 文本键已存在: {cand!r}")
            label = cand
        else:
            prefix = "MJID_H_" if field == "ヘルプ" else "MJID_"
            base_slug = old_label.removeprefix(prefix) if old_label.startswith(prefix) else f"Job_{_fnv1_64_low32(jid):08x}"
            if not base_slug or not base_slug.isascii():
                base_slug = f"Job_{_fnv1_64_low32(jid):08x}"
            # Strip trailing _CustomN when forking repeatedly
            if "_Custom" in base_slug:
                stem, tail = base_slug.rsplit("_Custom", 1)
                if tail.isdigit() and stem:
                    base_slug = stem
            idx = 1
            while True:
                cand = f"{prefix}{base_slug}_Custom{idx}"
                if cand not in self.cur_msg_doc.labels:
                    label = cand
                    break
                idx += 1

        if old_blob is not None and (initial_text is None or str(initial_text) == old_text):
            # Preserve exact raw binary entry (arg tags, mixed literal braces, control codes)
            self.cur_msg_doc._set_blob(label, old_blob)
        else:
            cur_text = str(initial_text) if initial_text is not None else old_text
            _write_edited_msbt_text(
                self.cur_msg_doc,
                label,
                cur_text,
                source_label=old_label or None,
            )
        self._created_msg_labels.add(label)
        if initial_text is not None:
            self._edited_msg_labels.setdefault(label, set()).add(jid)
        row.values[field] = label
        self._prune_orphan_created_labels()
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return label

    def _coerce_field_changes(self, jid: str, changes: dict[str, Any]) -> tuple[gb.Row, dict[str, Any]]:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        fmap = {f.unique_name: f for f in self.jobs_table().fields}
        valid_jids = {r.key for r in self.jobs_table().rows if r.key}

        coerced: dict[str, Any] = {}
        for uname, raw_val in changes.items():
            if uname not in fmap:
                raise KeyError(f"兵種表不包含字段: {uname}")
            fdef = fmap[uname]
            val = _coerce_job_field(fdef, raw_val)
            if fdef.ftype == "ref" and val and val not in valid_jids:
                raise ValueError(f"引用字段 {uname} 指向不存在的兵种: {val!r}")
            coerced[uname] = val
        return row, coerced

    def update_job_fields(self, jid: str, changes: dict[str, Any]) -> list[str]:
        """Validate and apply field updates to a single Job row (never auto-syncs asymmetric refs)."""
        row, coerced = self._coerce_field_changes(jid, changes)
        applied: list[str] = []
        for uname, val in coerced.items():
            if _norm_val(row.values.get(uname)) != _norm_val(val):
                row.values[uname] = copy.deepcopy(val)
                applied.append(uname)
        if applied:
            self._prune_orphan_created_labels()
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return applied

    def apply_job_form_edits(
        self,
        jid: str,
        field_changes: dict[str, Any],
        *,
        name_text: str | None = None,
        help_text: str | None = None,
    ) -> list[str]:
        """Atomically validate & apply both Job.bin field changes and MSBT texts in one memory transaction."""
        row, coerced = self._coerce_field_changes(jid, field_changes)
        want_name = name_text is not None and name_text != self.job_name(jid)
        want_help = help_text is not None and help_text != self.job_help(jid)
        if (want_name or want_help) and self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法编辑兵种中文文本")

        row_snap = copy.deepcopy(row.values)
        msg_snap = copy.deepcopy(self.cur_msg_doc) if self.cur_msg_doc is not None else None
        created_snap = set(self._created_msg_labels)
        edited_snap = {k: set(v) for k, v in self._edited_msg_labels.items()}
        try:
            applied: list[str] = []
            for uname, val in coerced.items():
                if _norm_val(row.values.get(uname)) != _norm_val(val):
                    row.values[uname] = copy.deepcopy(val)
                    applied.append(uname)
            if want_name:
                assert name_text is not None
                self.set_job_text(jid, "名前", name_text)
                applied.append("MSBT:名前")
            if want_help:
                assert help_text is not None
                self.set_job_text(jid, "ヘルプ", help_text)
                applied.append("MSBT:ヘルプ")
            if applied:
                self._prune_orphan_created_labels()
                self._edit_seq += 1
                self._recompute_dirty_flags()
            return applied
        except Exception:
            row.values = row_snap
            self.cur_msg_doc = msg_snap
            self._created_msg_labels = created_snap
            self._edited_msg_labels = edited_snap
            self._recompute_dirty_flags()
            raise

    def apply_stat_group_op(
        self,
        jid: str,
        group_suffix: str,
        *,
        delta: int = 0,
        scale: float | None = None,
        set_value: int | None = None,
        include_extra: bool = False,
    ) -> list[str]:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        grp = next((g for g in STAT_GROUPS if g[0] == group_suffix), None)
        if grp is None:
            raise ValueError(f"未知能力组后缀: {group_suffix!r}")
        _suf, _lbl, _inf, ftype, _dmin, _dmax = grp
        type_lo, type_hi = SCALAR_TYPE_BOUNDS[ftype]
        target_stats = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        updates: dict[str, int] = {}
        for jp, _zh in target_stats:
            uname = f"{jp}{group_suffix}"
            fdef = self.field_def(uname)
            bounds = decode_extra_bounds(fdef)
            lo = max(type_lo, int(bounds[0])) if bounds else type_lo
            hi = min(type_hi, int(bounds[1])) if bounds else type_hi
            cur_v = int(row.values.get(uname, 0))
            if set_value is not None:
                nv = int(set_value)
            elif scale is not None:
                nv = int(round(cur_v * float(scale)))
            else:
                nv = cur_v + int(delta)
            nv = max(lo, min(hi, nv))
            updates[uname] = nv
        return self.update_job_fields(jid, updates)

    def copy_from_job(
        self,
        target_jid: str,
        source_jid: str,
        *,
        sections: tuple[str, ...] = ("stats",),
    ) -> list[str]:
        tgt = self.find_job_row(target_jid)
        src = self.find_job_row(source_jid)
        if tgt is None or src is None:
            raise KeyError(f"兵种不存在: target={target_jid!r}, source={source_jid!r}")
        changes: dict[str, Any] = {}
        for sec in sections:
            if sec == "stats":
                for suf, *_ in STAT_GROUPS:
                    for jp, _ in STAT_FIELDS:
                        k = f"{jp}{suf}"
                        changes[k] = src.values[k]
            elif sec.startswith("stat_group:"):
                suf = sec.split(":", 1)[1]
                for jp, _ in STAT_FIELDS:
                    k = f"{jp}{suf}"
                    changes[k] = src.values[k]
            elif sec == "weapons":
                for _idx, jp, _, _ in WEAPON_APTITUDE_FIELDS:
                    changes[jp] = src.values[jp]
                    changes[f"{jp}#2"] = src.values[f"{jp}#2"]
                for sh in SHARED_CHOICE_FIELDS:
                    changes[sh] = src.values[sh]
                changes["専用装備"] = copy.deepcopy(src.values["専用装備"])
            elif sec == "skills":
                for sf, _ in SKILL_ARRAY_FIELDS:
                    changes[sf] = copy.deepcopy(src.values[sf])
            elif sec == "cc":
                for k in ("CC必要条件", "CC秘匿条件", "CC必要アイテム", "CC禁止キャラ", "不合格係数", "返還試験", "CC表示武器", "性別"):
                    changes[k] = copy.deepcopy(src.values[k])
            elif sec == "appearance":
                for k in ("アイコン名", "アセットフラグ"):
                    changes[k] = copy.deepcopy(src.values[k])
            else:
                raise ValueError(f"未知复制分区: {sec!r}")
        return self.update_job_fields(target_jid, changes)

    def sync_with_dismount_partner(
        self,
        jid: str,
        *,
        sections: tuple[str, ...] = ("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5", "weapons", "skills"),
    ) -> tuple[str, list[str]]:
        dm, _exp = self.dismount_of(jid)
        partner = dm or self.mounted_of(jid)
        if not partner:
            raise ValueError(f"兵种 {jid} 未找到关联的骑乘/下马形态")
        applied = self.copy_from_job(partner, jid, sections=sections)
        return partner, applied

    def resolve_batch_target_jids(
        self,
        scope: str,
        *,
        current_jid: str | None = None,
        filtered_jids: list[str] | tuple[str, ...] | None = None,
        custom_jids: list[str] | tuple[str, ...] | None = None,
        include_dismount: bool = False,
        include_enemy: bool = False,
    ) -> list[str]:
        """Resolve an ordered, deduplicated list of target JIDs for a batch edit scope."""
        statuses = self.all_job_statuses()
        st_by_jid = {st.jid: st for st in statuses}
        order = [st.jid for st in statuses]
        selected: set[str] = set()

        if scope == "current":
            if current_jid and current_jid in st_by_jid:
                selected.add(current_jid)
                if include_dismount:
                    dm, _exp = self.dismount_of(current_jid)
                    if dm and dm in st_by_jid:
                        selected.add(dm)
        elif scope == "filtered":
            for jid in (filtered_jids or ()):
                st = st_by_jid.get(jid)
                if st is None or st.category == "placeholder":
                    continue
                selected.add(jid)
                if include_dismount:
                    dm, _exp = self.dismount_of(jid)
                    if dm and dm in st_by_jid:
                        selected.add(dm)
        elif scope == "playable":
            for st in statuses:
                if st.category == "playable":
                    selected.add(st.jid)
                elif st.category == "dismount" and include_dismount:
                    selected.add(st.jid)
                elif st.category == "enemy" and include_enemy:
                    selected.add(st.jid)
        elif scope == "all":
            for st in statuses:
                if st.category == "placeholder":
                    continue
                if st.category == "dismount" and not include_dismount:
                    continue
                if st.category == "enemy" and not include_enemy:
                    continue
                selected.add(st.jid)
        elif scope == "custom":
            for jid in (custom_jids or ()):
                if jid in st_by_jid:
                    selected.add(jid)
        else:
            raise ValueError(f"未知批量作用范围: {scope!r}")

        return [jid for jid in order if jid in selected]

    def batch_edit_jobs(
        self,
        target_jids: list[str] | tuple[str, ...],
        op_type: str,
        params: dict[str, Any],
        *,
        clamp: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Atomically preview (`dry_run=True`) or apply a batch operation across multiple jobs."""
        seen: set[str] = set()
        targets: list[tuple[str, gb.Row]] = []
        for jid in target_jids:
            if jid in seen:
                continue
            seen.add(jid)
            row = self.find_job_row(jid)
            if row is None:
                raise KeyError(f"找不到目标兵种: {jid}")
            targets.append((jid, row))

        if not targets:
            return {
                "target_count": 0,
                "changed_jobs": 0,
                "changed_fields": 0,
                "clamped_count": 0,
                "changed_jids": [],
                "sample_diffs": [],
            }

        clamped_count = 0

        def _apply_scalar(
            uname: str,
            raw_new: int,
            *,
            bounds_override: tuple[int, int] | None = None,
        ) -> int:
            nonlocal clamped_count
            fdef = self.field_def(uname)
            type_lo, type_hi = SCALAR_TYPE_BOUNDS[fdef.ftype]
            bounds = decode_extra_bounds(fdef)
            lo = max(type_lo, int(bounds[0])) if bounds else type_lo
            hi = min(type_hi, int(bounds[1])) if bounds else type_hi
            if bounds_override is not None:
                lo = max(lo, int(bounds_override[0]))
                hi = min(hi, int(bounds_override[1]))
            if raw_new < lo or raw_new > hi:
                if clamp:
                    clamped_count += 1
                    return max(lo, min(hi, raw_new))
                raise ValueError(f"字段 {uname} 结果 {raw_new} 超出合法范围 [{lo}, {hi}]")
            return raw_new

        # Validate operation parameters upfront
        valid_stat_suffixes = {g[0]: g for g in STAT_GROUPS}
        valid_weapon_jps = {jp for _i, jp, _zh, _c in WEAPON_APTITUDE_FIELDS}
        valid_skill_fields = {sf for sf, _ in SKILL_ARRAY_FIELDS}

        if op_type == "stat_group":
            suf = str(params.get("group_suffix", ""))
            if suf not in valid_stat_suffixes:
                raise ValueError(f"未知能力组后缀: {suf!r}")
            mode = str(params.get("mode", "delta"))
            if mode not in ("delta", "scale", "set"):
                raise ValueError(f"未知能力调整模式: {mode!r}")
            raw_val = params.get("value")
            if raw_val is None or isinstance(raw_val, bool):
                raise ValueError("请输入有效的调整数值")
            num_val = float(raw_val) if mode == "scale" else int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
            include_extra = bool(params.get("include_extra", False))
            stat_list = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        elif op_type == "move":
            move_field = str(params.get("field", "移動"))
            if move_field not in ("移動", "移動#2", "移動#3", "total"):
                raise ValueError(f"未知移动力目标字段: {move_field!r}")
            mode = str(params.get("mode", "delta"))
            if mode not in ("delta", "set", "min"):
                raise ValueError(f"未知移动力调整模式: {mode!r}")
            raw_val = params.get("value")
            if raw_val is None or isinstance(raw_val, bool):
                raise ValueError("请输入有效的移动力数值")
            num_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
        elif op_type == "sex":
            raw_val = params.get("value", 0)
            sex_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
            if sex_val not in SEX_LABELS:
                raise ValueError(f"性别限制值非法: {sex_val!r}")
        elif op_type == "weapon":
            mode = str(params.get("mode", "unlock"))
            if mode not in ("unlock", "set", "clear_cc"):
                raise ValueError(f"未知武器资质调整模式: {mode!r}")
            target_wp = str(params.get("target", "phys"))
            if mode == "clear_cc":
                wp_fields: list[str] = []
            elif target_wp == "phys":
                wp_fields = ["剣", "槍", "斧", "弓", "格闘"]
            elif target_wp == "magic":
                wp_fields = ["黒魔", "白魔"]
            elif target_wp == "all":
                wp_fields = ["剣", "槍", "斧", "弓", "格闘", "黒魔", "白魔"]
            elif target_wp in valid_weapon_jps:
                wp_fields = [target_wp]
            else:
                raise ValueError(f"未知武器/资质目标: {target_wp!r}")
            if mode == "set":
                raw_val = params.get("value", 0)
                wp_set_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
        elif op_type == "skill":
            sk_field = str(params.get("field", ""))
            if sk_field not in valid_skill_fields:
                raise ValueError(f"未知技能数组字段: {sk_field!r}")
            mode = str(params.get("mode", "add"))
            if mode not in ("add", "remove", "replace"):
                raise ValueError(f"未知技能批量操作模式: {mode!r}")
            sid = str(params.get("sid", "") or "").strip()
            old_sid = str(params.get("old_sid", "") or "").strip()
            if not sid:
                raise ValueError("请选择目标技能 SID")
            if mode == "replace" and not old_sid:
                raise ValueError("替换技能时必须选择原技能 SID")
        elif op_type == "cc_cond":
            mode = str(params.get("mode", "clear_both"))
            if mode not in ("clear_req", "clear_hid", "clear_both", "remove_token"):
                raise ValueError(f"未知转职条件操作模式: {mode!r}")
            cond_token = str(params.get("token", "") or "").strip()
            if mode == "remove_token" and not cond_token:
                raise ValueError("移除指定条件时必须选择一个条件标记")
        elif op_type == "cc_item":
            mode = str(params.get("mode", "clear"))
            if mode not in ("clear", "set"):
                raise ValueError(f"未知转职道具操作模式: {mode!r}")
            cc_iid = str(params.get("iid", "") or "").strip()
            if mode == "set" and not cc_iid:
                raise ValueError("统一设置转职道具时必须选择一个道具 IID")
        elif op_type == "cc_banned":
            mode = str(params.get("mode", "clear"))
            if mode not in ("clear", "remove_pid"):
                raise ValueError(f"未知禁止角色操作模式: {mode!r}")
            ban_pid = str(params.get("pid", "") or "").strip()
            if mode == "remove_pid" and not ban_pid:
                raise ValueError("移除指定禁止角色时必须选择一个角色 PID")
        else:
            raise ValueError(f"未知批量操作类型: {op_type!r}")

        staged: list[tuple[str, gb.Row, dict[str, Any]]] = []
        sample_diffs: list[str] = []
        changed_fields = 0

        for jid, row in targets:
            changes: dict[str, Any] = {}
            if op_type == "stat_group":
                for jp, _zh in stat_list:
                    uname = f"{jp}{suf}"
                    cur_v = int(row.values.get(uname, 0))
                    if mode == "delta":
                        nv = _apply_scalar(uname, cur_v + int(num_val))
                    elif mode == "scale":
                        nv = _apply_scalar(uname, int(round(cur_v * float(num_val))))
                    else:
                        nv = _apply_scalar(uname, int(num_val))
                    if nv != cur_v:
                        changes[uname] = nv
            elif op_type == "move":
                if move_field == "total":
                    base_m = int(row.values.get("移動", 0))
                    cur_b = int(row.values.get("移動#2", 0))
                    cur_total = base_m + cur_b
                    if mode == "delta":
                        want_b = cur_b + int(num_val)
                    elif mode == "set":
                        want_b = int(num_val) - base_m
                    else:
                        want_b = (int(num_val) - base_m) if cur_total < int(num_val) else cur_b
                    nv = _apply_scalar("移動#2", want_b)
                    if nv != cur_b:
                        changes["移動#2"] = nv
                else:
                    cur_v = int(row.values.get(move_field, 0))
                    if mode == "delta":
                        raw_nv = cur_v + int(num_val)
                    elif mode == "set":
                        raw_nv = int(num_val)
                    else:
                        raw_nv = max(cur_v, int(num_val))
                    nv = _apply_scalar(move_field, raw_nv)
                    if nv != cur_v:
                        changes[move_field] = nv
            elif op_type == "sex":
                cur_v = int(row.values.get("性別", 0))
                if sex_val != cur_v:
                    changes["性別"] = sex_val
            elif op_type == "weapon":
                if mode == "clear_cc":
                    for _i, jp, _zh, _c in WEAPON_APTITUDE_FIELDS:
                        k2 = f"{jp}#2"
                        if int(row.values.get(k2, 0)) != 0:
                            changes[k2] = 0
                    for sf in SHARED_CHOICE_FIELDS:
                        if int(row.values.get(sf, SHARED_CHOICE_NONE)) != SHARED_CHOICE_NONE:
                            changes[sf] = SHARED_CHOICE_NONE
                elif mode == "unlock":
                    for jp in wp_fields:
                        if int(row.values.get(jp, -1)) < 0:
                            changes[jp] = 0
                else:
                    for jp in wp_fields:
                        nv = _apply_scalar(jp, wp_set_val, bounds_override=WEAPON_BONUS_BOUNDS)
                        if int(row.values.get(jp, -1)) != nv:
                            changes[jp] = nv
            elif op_type == "skill":
                cur_list = list(row.values.get(sk_field, []) or [])
                if mode == "add":
                    if sid not in cur_list:
                        changes[sk_field] = cur_list + [sid]
                elif mode == "remove":
                    nxt = [x for x in cur_list if x != sid]
                    if nxt != cur_list:
                        changes[sk_field] = nxt
                else:
                    if old_sid != sid and old_sid in cur_list:
                        already_has_new = sid in cur_list
                        nxt: list[str] = []
                        inserted_new = False
                        for x in cur_list:
                            if x == old_sid:
                                if not already_has_new and not inserted_new:
                                    nxt.append(sid)
                                    inserted_new = True
                            else:
                                nxt.append(x)
                        if nxt != cur_list:
                            changes[sk_field] = nxt
            elif op_type == "cc_cond":
                if mode in ("clear_req", "clear_both") and (row.values.get("CC必要条件") or []):
                    changes["CC必要条件"] = []
                if mode in ("clear_hid", "clear_both") and (row.values.get("CC秘匿条件") or []):
                    changes["CC秘匿条件"] = []
                if mode == "remove_token":
                    for cf in ("CC必要条件", "CC秘匿条件"):
                        cur_grps = [list(g) for g in (row.values.get(cf) or [])]
                        nxt_grps = [[t for t in g if t != cond_token] for g in cur_grps]
                        nxt_grps = [g for g in nxt_grps if g]
                        if nxt_grps != cur_grps:
                            changes[cf] = nxt_grps
            elif op_type == "cc_item":
                cur_v = str(row.values.get("CC必要アイテム", "") or "")
                want_v = "" if mode == "clear" else cc_iid
                if want_v != cur_v:
                    changes["CC必要アイテム"] = want_v
            elif op_type == "cc_banned":
                cur_list = list(row.values.get("CC禁止キャラ", []) or [])
                if mode == "clear":
                    if cur_list:
                        changes["CC禁止キャラ"] = []
                else:
                    nxt = [p for p in cur_list if p != ban_pid]
                    if nxt != cur_list:
                        changes["CC禁止キャラ"] = nxt

            if not changes:
                continue
            # Validate coerced values atomically before applying anything
            _r, coerced = self._coerce_field_changes(jid, changes)
            staged.append((jid, row, coerced))
            changed_fields += len(coerced)
            if len(sample_diffs) < 20:
                items_str = ", ".join(
                    f"{FIELD_LABELS_ZH.get(k, k)} {row.values.get(k)!r}→{v!r}"
                    for k, v in list(coerced.items())[:3]
                )
                more = f" 等{len(coerced)}项" if len(coerced) > 3 else ""
                sample_diffs.append(f"{self.job_name(jid)} ({jid}): {items_str}{more}")

        if not dry_run and staged:
            for _jid, row, coerced in staged:
                for uname, val in coerced.items():
                    row.values[uname] = copy.deepcopy(val)
            self._prune_orphan_created_labels()
            self._edit_seq += 1
            self._recompute_dirty_flags()

        return {
            "target_count": len(targets),
            "changed_jobs": len(staged),
            "changed_fields": changed_fields,
            "clamped_count": clamped_count,
            "changed_jids": [jid for jid, _r, _c in staged],
            "sample_diffs": sample_diffs,
        }

    def _revert_job_labels(
        self,
        jid: str,
        target_row: gb.Row,
        target_state: dict[str, Any],
        *,
        revert_shared_text: bool = False,
    ) -> bool:
        """Safely restore MSBT labels for `jid` (including exact arg tags/raw blobs) without clobbering other jobs."""
        changed = False
        if self.cur_msg_doc is None:
            return False
        if self._prune_orphan_created_labels():
            changed = True
        cur_state = self._cur_msg_state()
        for field in ("名前", "ヘルプ"):
            lbl = str(target_row.values.get(field, "") or "")
            if not lbl or lbl not in target_state["texts"]:
                continue
            editors = self._edited_msg_labels.get(lbl, set())
            jid_edited = jid in editors
            other_editors = editors - {jid}
            other_users = [k for k in self.find_shared_text_users(lbl, field) if k != jid]
            # Never clobber a shared label actively edited by another job (unless caller explicitly requested it)
            if other_editors and not revert_shared_text:
                editors.discard(jid)
                continue
            # If another job shares this label and `jid` never edited it, preserve its text unless explicit
            if other_users and not jid_edited and not revert_shared_text:
                continue
            if _msg_entry_sig(cur_state, lbl) != _msg_entry_sig(target_state, lbl):
                raw_blob = target_state["raw_blobs"].get(lbl)
                if raw_blob is not None:
                    self.cur_msg_doc._set_blob(lbl, raw_blob)
                elif lbl in target_state["arg_segments"]:
                    self.cur_msg_doc.set_segments(lbl, target_state["arg_segments"][lbl])
                else:
                    self.cur_msg_doc.set_text(
                        lbl,
                        target_state["texts"][lbl],
                        encode_args=(lbl in target_state["arg_labels"]),
                    )
                changed = True
            editors.discard(jid)
            if not editors:
                self._edited_msg_labels.pop(lbl, None)
        return changed

    def _ensure_support_group_for_restore(self, target_sup: str, source_bf: gb.BinFile, source_label: str) -> bool:
        """Ensure `target_sup` exists in `cur_job`'s 支援効果 table before restoring a job's binding.

        If the group was deleted in this session but exists in `source_bf`, restore it automatically
        and reindex groups so undo/restore never leaves a dangling `支援効果` reference.
        """
        if not target_sup:
            return False
        if self._find_support_group(self.cur_job, target_sup) is not None:
            return False
        src_g = self._find_support_group(source_bf, target_sup)
        st = self.support_table()
        if src_g is not None and st is not None:
            st.groups.append(copy.deepcopy(src_g))
            self._reindex_support_groups(st)
            return True
        raise ValueError(
            f"无法恢复支援效果引用「{target_sup}」：当前 支援効果 表与{source_label}中均不存在该分组。"
        )

    def undo_job(self, jid: str, *, revert_shared_text: bool = False) -> bool:
        """Revert `jid` back to the active Mod baseline without clobbering other jobs' MSBT edits."""
        row = self.find_job_row(jid)
        base_r = self._base_job_map.get(jid)
        if row is None or base_r is None:
            return False
        changed = False
        old_cur_labels = {str(row.values.get(f, "") or "") for f in ("名前", "ヘルプ")}
        if self._row_changed_fields(base_r, row):
            base_sup = str(base_r.values.get("支援効果", "") or "")
            if self._ensure_support_group_for_restore(base_sup, self.base_job, "底稿"):
                changed = True
            row.values = copy.deepcopy(base_r.values)
            changed = True
        for lbl in old_cur_labels:
            if lbl in self._edited_msg_labels and lbl not in {str(base_r.values.get(f, "") or "") for f in ("名前", "ヘルプ")}:
                self._edited_msg_labels[lbl].discard(jid)
                if not self._edited_msg_labels[lbl]:
                    self._edited_msg_labels.pop(lbl, None)
        if self._revert_job_labels(jid, base_r, self._base_msg_state, revert_shared_text=revert_shared_text):
            changed = True
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def restore_job_vanilla(self, jid: str, *, revert_shared_text: bool = False) -> bool:
        """Restore `jid` back to vanilla `Job.bin` & vanilla `Job.msbt.zst`, pruning orphaned labels."""
        row = self.find_job_row(jid)
        van_r = self._van_job_map.get(jid)
        if row is None or van_r is None:
            return False
        changed = False
        old_cur_labels = {str(row.values.get(f, "") or "") for f in ("名前", "ヘルプ")}
        if self._row_changed_fields(van_r, row):
            van_sup = str(van_r.values.get("支援効果", "") or "")
            if self._ensure_support_group_for_restore(van_sup, self.van_job, "原版"):
                changed = True
            row.values = copy.deepcopy(van_r.values)
            changed = True
        for lbl in old_cur_labels:
            if lbl in self._edited_msg_labels and lbl not in {str(van_r.values.get(f, "") or "") for f in ("名前", "ヘルプ")}:
                self._edited_msg_labels[lbl].discard(jid)
                if not self._edited_msg_labels[lbl]:
                    self._edited_msg_labels.pop(lbl, None)
        if self._revert_job_labels(jid, van_r, self._van_msg_state, revert_shared_text=revert_shared_text):
            changed = True
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def restore_field_vanilla(self, jid: str, uname: str) -> bool:
        row = self.find_job_row(jid)
        van_r = self._van_job_map.get(jid)
        if row is None or van_r is None or uname not in van_r.values:
            return False
        if _norm_val(row.values.get(uname)) == _norm_val(van_r.values.get(uname)):
            return False
        if uname == "支援効果":
            self._ensure_support_group_for_restore(str(van_r.values.get("支援効果", "") or ""), self.van_job, "原版")
        row.values[uname] = copy.deepcopy(van_r.values[uname])
        self._prune_orphan_created_labels()
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def field_comparison(self, jid: str) -> list[dict[str, Any]]:
        row = self.find_job_row(jid)
        if row is None:
            return []
        van_r = self._van_job_map.get(jid)
        base_r = self._base_job_map.get(jid)
        out: list[dict[str, Any]] = []
        for fdef in self.jobs_table().fields:
            u = fdef.unique_name
            vv = van_r.values.get(u) if van_r else None
            bv = base_r.values.get(u) if base_r else None
            cv = row.values.get(u)
            out.append({
                "unique_name": u,
                "orig_name": fdef.name,
                "zh_label": FIELD_LABELS_ZH.get(u, u),
                "ftype": fdef.ftype,
                "inferred": u in INFERRED_FIELDS,
                "van_val": vv,
                "mod_val": bv,
                "cur_val": cv,
                "changed_from_van": van_r is not None and _norm_val(vv) != _norm_val(cv),
                "changed_from_mod": base_r is not None and _norm_val(bv) != _norm_val(cv),
            })
        return out
