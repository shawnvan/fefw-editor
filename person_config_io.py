"""person_config_io.py - Save, RomFS/project export, and 3-way merge mixin for PersonConfigSession."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import g0_plan
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import msbt


class PersonExportIoMixin:
    """Atomic persistence, vanilla/RomFS safety guards, project/RomFS export, and 3-way merge."""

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

    def _vanilla_file_inodes(self, *, include_romfs: bool = True) -> set[tuple[int, int]]:
        return msb.collect_file_inodes(
            msb.protected_roots(
                self.van_root,
                self.van_gd,
                self.romfs_root,
                protect_romfs=include_romfs,
                include_romfs_root=False,
            )
        )

    def _ensure_not_protected_dir(
        self,
        target_dir: Path,
        label: str,
        *,
        protect_romfs: bool = True,
    ) -> None:
        msb.ensure_not_protected_dir(
            target_dir,
            label,
            self.van_root,
            self.van_gd,
            self.romfs_root,
            protect_romfs=protect_romfs,
            forbid_ancestor=False,
        )

    def _ensure_not_vanilla(
        self,
        target: Path,
        label: str,
        van_inodes: set[tuple[int, int]],
        *,
        protect_romfs: bool = True,
    ) -> None:
        msb.ensure_not_vanilla_file(
            target,
            label,
            van_inodes,
            self.van_root,
            self.van_gd,
            self.romfs_root,
            protect_romfs=protect_romfs,
        )

    def save_to_mod_dir(self, target_data_root: Path | None = None) -> dict[str, Any]:
        """Atomically save edited GameData/Msg/UI assets back to mod directory (syncing G0 metadata strictly)."""
        raw_target = target_data_root or self.mod_data_root
        if raw_target is None:
            raise ValueError("未加载可写 Mod 目录，请使用「导出 romfs/ Mod…」")

        data_root = mp.resolve_mod_data_root(Path(raw_target))
        staged: list[tuple[Path, bytes]] = []
        updated_files: list[str] = []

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
        # Always enforce read-only RomFS protection: if user configured the same dir (or symlink) as both
        # active Mod and RomFS asset source, refuse saving until they clear/switch RomFS source explicitly.
        protect_romfs = True
        self._ensure_not_protected_dir(data_root, "保存回 Mod 目录", protect_romfs=protect_romfs)
        van_inodes = self._vanilla_file_inodes(include_romfs=protect_romfs)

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

            g0_bins: list[tuple[str, Path, Path, bytes]] = []
            g0_msgs: list[tuple[str, Path | None, Path, bytes, bytes | None]] = []

            for slot, rel in self._bin_specs.items():
                if not self.dirty_bins[slot]:
                    continue
                dest = gd_dir / rel
                blob = gb.write_bin(self.cur_bins[slot])
                staged.append((dest, blob))
                updated_files.append(str(dest))
                if pack_root is not None:
                    g0_bins.append((f"GameData/{rel}", self.van_gd / rel, dest, blob))

            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                if not self.dirty_msgs[mkey] or self.msg_docs[mkey] is None:
                    continue
                raw_msbt = self.msg_docs[mkey].to_bytes()
                zblob = msb.compress_msbt_bytes(raw_msbt, level=19)
                dest = data_root / "Msg" / "CNzh" / fname
                staged.append((dest, zblob))
                updated_files.append(str(dest))
                if pack_root is not None:
                    g0_msgs.append((f"Msg/CNzh/{fname}", self.van_msg_paths[mkey], dest, zblob, raw_msbt))

            g0_synced = False
            if pack_root is not None and (g0_bins or g0_msgs):
                staged.extend(
                    msb.stage_g0_metadata(
                        pack_root,
                        data_root,
                        bin_entries=g0_bins,
                        msg_entries=g0_msgs,
                        enforce_native_compat=False,
                        verify_manifest_paths=True,
                        missing_res_hint="请改用「导出 romfs/ Mod…」或「保存补丁工程…」",
                    )
                )
                g0_synced = True

            # Stage Spine portrait files
            for dest, blob, _rel in msb.stage_spine_portraits(self.staged_portraits, data_root):
                staged.append((dest, blob))
                updated_files.append(str(dest))

            # Clone Face*.arc.zst textures for forked FIDs when saving to a plain romfs mod
            face_arc_cnt = 0
            face_warnings: list[str] = []
            if pack_root is None:
                face_writes, face_arc_cnt, face_warnings = self._build_forked_face_arc_writes(data_root)
                for dest, blob in face_writes:
                    staged.append((dest, blob))
                    updated_files.append(str(dest))
            else:
                active_fids = {r.key for r in self.asset_appearance_table().rows if r.key}
                active_forks = [
                    nf for nf, sf in self.forked_fid_sources.items()
                    if nf in active_fids and sf and sf != nf
                ]
                if active_forks:
                    face_warnings.append(
                        f"当前为 G0 增量 Mod，未自动写入 Face*.arc.zst；"
                        f"如需为独立容姿 ({', '.join(sorted(active_forks)[:5])}) 补齐头像贴图，请使用「导出 romfs/ Mod…」。"
                    )

            if not staged:
                return {"files": [], "g0_synced": False, "face_arcs": 0, "warnings": face_warnings}

            for dest, _ in staged:
                self._ensure_not_vanilla(dest, "保存回 Mod 目录", van_inodes, protect_romfs=protect_romfs)

            msb.commit_staged_files_with_backup(staged)

            if same_mod_root:
                self.mod_gd = gd_dir
            if saved_skill_keys is not None:
                self._known_skill_keys |= saved_skill_keys
            self._commit_in_memory_baseline()
            return {
                "files": updated_files,
                "g0_synced": g0_synced,
                "face_arcs": face_arc_cnt,
                "warnings": face_warnings,
            }

    def export_romfs(self, out_romfs_dir: Path) -> dict[str, Any]:
        """Export modified character bins, MSBT texts, Spine portraits, and forked Face*.arc packs as `romfs/`."""
        out_romfs_dir = Path(out_romfs_dir)
        self._ensure_not_protected_dir(out_romfs_dir, "导出 romfs", protect_romfs=True)
        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        counts: dict[str, Any] = {"gamedata": 0, "msg": 0, "assets": 0, "face_arcs": 0, "warnings": []}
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

            for mkey, fname in (("person", "Person.msbt.zst"), ("roster", "Roster.msbt.zst")):
                doc = self.msg_docs[mkey]
                if doc is None:
                    continue
                if self.dirty_msgs[mkey] or doc.get_texts() != self._van_msgs[mkey]:
                    dest = out_romfs_dir / "Msg" / "CNzh" / fname
                    writes.append((dest, msb.compress_msbt_doc(doc, level=19)))
                    counts["msg"] += 1

            all_portraits = {**self.existing_mod_portraits, **self.staged_portraits}
            for dest_p, blob, _rel in msb.stage_spine_portraits(all_portraits, out_romfs_dir):
                writes.append((dest_p, blob))
                counts["assets"] += 1

            face_writes, face_arc_cnt, face_warnings = self._build_forked_face_arc_writes(out_romfs_dir)
            writes.extend(face_writes)
            counts["face_arcs"] = face_arc_cnt
            counts["warnings"] = face_warnings

            for dest, _ in writes:
                self._ensure_not_vanilla(dest, "导出 romfs", van_inodes)
            mp.atomic_commit_files(writes, [])
            return counts

    def export_project(self, project_dir: Path, *, name: str | None = None) -> dict[str, Any]:
        """Export modified character diffs + Spine assets incrementally into a `mod_project` directory."""
        project_dir = Path(project_dir)
        self._ensure_not_protected_dir(project_dir, "导出补丁工程", protect_romfs=True)
        project_dir.mkdir(parents=True, exist_ok=True)
        proj_fs_id = msb.dir_fs_id(project_dir)
        van_inodes = self._vanilla_file_inodes(include_romfs=True)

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
                plan = msb.plan_three_way_bin_patch(
                    project_dir,
                    rel,
                    self.van_bins[slot],
                    self.base_bins[slot],
                    self.cur_bins[slot],
                    snap["bins"][slot] if snap is not None else None,
                    validate_growth=True,
                )
                if plan is None:
                    continue
                expected_originals[plan["dest"]] = plan["disk_raw"]
                if plan["action"] == "write":
                    writes.append((plan["dest"], plan["patch_bytes"]))
                    if rel not in gd_patches:
                        gd_patches.append(rel)
                    if slot in ("person", "growth", "costume"):
                        candidate_skill_check_bins[rel] = plan["merged_bf"]
                else:
                    if plan["action"] == "unlink":
                        unlinks.append(plan["dest"])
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

                if snap is not None:
                    psnap = snap["msgs"][mkey]
                    prev_t, prev_a, prev_s = psnap["texts"], psnap["arg_labels"], psnap["arg_segments"]
                else:
                    prev_t, prev_a, prev_s = msb.reconcile_first_export_arg_msg_baseline(
                        van_t, van_a, van_s,
                        self._base_msgs[mkey], self._base_arg_labels[mkey], self._base_arg_segments[mkey],
                        disk_t, disk_a, disk_s,
                        has_disk=(disk_raw is not None),
                    )

                if msb.arg_msg_states_equal(prev_t, prev_a, prev_s, cur_t, cur_a, cur_s):
                    continue
                expected_originals[dest] = disk_raw

                merged_t, merged_a, merged_s = msb.three_way_merge_arg_msgs(
                    prev_t, prev_a, prev_s, disk_t, disk_a, disk_s, cur_t, cur_a, cur_s, fname=fname,
                )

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

            assets_root = project_dir / "assets" / "romfs"
            existing_assets = set(msb.list_project_assets(project_dir))

            all_portraits = {**self.existing_mod_portraits, **self.staged_portraits}
            for dest_p, blob, rel_a in msb.stage_spine_portraits(all_portraits, assets_root):
                writes.append((dest_p, blob))
                existing_assets.add(rel_a)

            face_writes, face_arc_cnt, face_warnings = self._build_forked_face_arc_writes(assets_root)
            for dest_f, blob in face_writes:
                writes.append((dest_f, blob))
                existing_assets.add(dest_f.relative_to(assets_root).as_posix())

            manifest = msb.build_updated_manifest(
                existing,
                name=name or existing.get("name", "custom-character-mod"),
                default_name="custom-character-mod",
                gd_patches=gd_patches,
                msg_patches=msg_patches,
                asset_files=sorted(existing_assets),
                sort_patches=True,
            )
            writes.append((manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))

            for dest, _blob in writes:
                self._ensure_not_vanilla(dest, "导出补丁工程", van_inodes, protect_romfs=True)
            for dest in unlinks:
                self._ensure_not_vanilla(dest, "导出补丁工程", van_inodes, protect_romfs=True)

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
            # Keep persisted mod.json clean; expose runtime face_arcs & warnings via report + returned dict
            self.last_project_export_report = {
                "face_arcs": face_arc_cnt,
                "warnings": list(face_warnings),
            }
            ret = dict(manifest)
            ret["face_arcs"] = face_arc_cnt
            ret["warnings"] = list(face_warnings)
            return ret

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
            ("只读游戏素材目录 (RomFS)", self.romfs_root),
            ("当前已加载 Mod", self.mod_data_root),
            ("当前 Mod GameData", self.mod_gd),
        ):
            if protected is not None and self._paths_overlap(out_romfs_dir, protected):
                raise ValueError(f"输出目录不能与{label}相同或嵌套重叠: {out_romfs_dir}")

        self._ensure_not_protected_dir(out_romfs_dir, "三路合并输出", protect_romfs=True)
        van_inodes = self._vanilla_file_inodes(include_romfs=True)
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
            self._refresh_existing_mod_face_arcs()
        self.staged_portraits.clear()
        self._deleted_person_ids.clear()
        self._removed_person_rows.clear()
        self._rebuild_baseline_caches()
        self._session_rev += 1
