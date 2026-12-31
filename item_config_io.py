"""item_config_io.py - Dirty tracking, vanilla-target guards, diff/patch, and atomic save/export mixin."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
from typing import Any
import uuid

import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import msbt

_sha256_bytes = msb.sha256_bytes


class ItemExportIoMixin:
    """Dirty summaries, vanilla/hardlink guards, MSBT/BIN baseline matching, and atomic export/save."""

    def _snapshot_base_disk_shas(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for rel in ("Item.bin", "Legion.bin", "Skill.bin"):
            out[rel] = self._file_sha256_hex(self.mod_gd / rel) if self.mod_gd else None
        return out

    def has_unsaved_changes(self) -> bool:
        return bool(
            self._item_dirty
            or self._legion_dirty
            or self._skill_dirty
            or self._msg_dirty
            or self._skill_msg_dirty
        )

    def unsaved_summary(self) -> list[str]:
        parts: list[str] = []
        if self._item_dirty:
            parts.append("Item.bin")
        if self._legion_dirty:
            parts.append("Legion.bin")
        if self._skill_dirty:
            parts.append("Skill.bin")
        if self._msg_dirty:
            parts.append("Item.msbt.zst")
        if self._skill_msg_dirty:
            parts.append("Skill.msbt.zst")
        return parts

    def dirty_summary(self) -> tuple[bool, bool, int]:
        """Return (any_bin_dirty_vs_base, any_msg_dirty_vs_base, total_diff_tables_vs_vanilla)."""
        diff_tables = len(gb.diff_bins(self.van_bf, self.cur_bf).get("tables", {}))
        return (
            (self._item_dirty or self._legion_dirty or self._skill_dirty),
            (self._msg_dirty or self._skill_msg_dirty),
            diff_tables,
        )

    def skill_dirty_summary(self) -> tuple[bool, bool, int]:
        """Return (skill_bin_dirty_vs_base, skill_msg_dirty_vs_base, skill_diff_tables_vs_vanilla)."""
        diff_tables = (
            len(gb.diff_bins(self.van_skill_bf, self.cur_skill_bf).get("tables", {}))
            if (self.van_skill_bf is not None and self.cur_skill_bf is not None)
            else 0
        )
        return self._skill_dirty, self._skill_msg_dirty, diff_tables

    def _doc_has_changes_vs_vanilla(
        self,
        doc: msbt.MsbtDocument | None,
        van_msgs: dict[str, str],
        van_arg_labels: set[str],
        van_arg_segments: dict[str, list[str | int]],
    ) -> bool:
        if doc is None:
            return False
        cur = self._read_doc_texts(doc)
        if cur != van_msgs:
            return True
        cur_args = doc.arg_labels()
        cur_segs = self._read_doc_arg_segments(doc)
        return any(
            (k in cur_args) != (k in van_arg_labels)
            or cur_segs.get(k) != van_arg_segments.get(k)
            for k in cur
        )

    def _msg_has_changes_vs_vanilla(self) -> bool:
        return self._doc_has_changes_vs_vanilla(
            self.item_msg_doc,
            self._van_item_msgs,
            self._van_item_arg_labels,
            self._van_item_arg_segments,
        )

    def _skill_msg_has_changes_vs_vanilla(self) -> bool:
        return self._doc_has_changes_vs_vanilla(
            self.skill_msg_doc,
            self._van_skill_msgs,
            self._van_skill_arg_labels,
            self._van_skill_arg_segments,
        )

    @staticmethod
    def _has_bin_diff(van_bf: gb.BinFile | None, cur_bf: gb.BinFile | None) -> bool:
        if van_bf is None or cur_bf is None:
            return False
        return bool(gb.diff_bins(van_bf, cur_bf).get("tables"))

    @staticmethod
    def _dir_fs_id(path: Path) -> tuple[int, int]:
        return msb.dir_fs_id(path)

    @staticmethod
    def _same_fs_entry(a: Path, b: Path) -> bool:
        return msb.same_fs_entry(a, b)

    @staticmethod
    def _is_same_or_within_fs(cand: Path, base: Path) -> bool:
        return msb.is_same_or_within_fs(cand, base)

    def _vanilla_baseline_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        seen: set[Path] = set()

        def _add(p: Path | None) -> None:
            if p is None or not p.is_dir():
                return
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                dirs.append(p)

        _add(self.van_gd)
        for msg_p in (self.van_item_msg_path, self.van_skill_msg_path):
            if msg_p is not None:
                _add(msg_p.parent)
                if msg_p.parent.parent.name.lower() == "msg":
                    _add(msg_p.parent.parent)
        for root in (self.vanilla_root, self.van_gd.parent, self.vanilla_root / "romfs"):
            if not root.is_dir():
                continue
            for sub in (
                "Msg", "CNzh", "TWzh", "JPja", "EUen", "USen",
                "EUde", "EUes", "EUfr", "EUit", "KRko",
                "Character", "Layout", "Sound", "Script", "UI", "Shaders",
            ):
                _add(mp._find_child_dir_ci(root, sub))
        return dirs

    def _vanilla_file_inodes(self) -> set[tuple[int, int]]:
        return msb.collect_file_inodes(
            self._vanilla_baseline_dirs(),
            extra_files=(
                self.van_item_path,
                self.van_legion_path,
                self.van_skill_path,
                self.van_item_msg_path,
                self.van_skill_msg_path,
            ),
        )

    def _ensure_dest_not_vanilla_file(
        self,
        dest: Path,
        action_name: str,
        *,
        rel_in_romfs: Path | None = None,
        van_inodes: set[tuple[int, int]] | None = None,
    ) -> None:
        for bdir in self._vanilla_baseline_dirs():
            if self._is_same_or_within_fs(dest, bdir):
                raise ValueError(f"{action_name}不能覆盖原版基线目录/文件: {dest}")

        if rel_in_romfs is not None and rel_in_romfs.parts:
            cands: list[Path] = [
                self.vanilla_root / rel_in_romfs,
                self.van_gd.parent / rel_in_romfs,
                self.vanilla_root / "romfs" / rel_in_romfs,
                self.van_gd.parent / "romfs" / rel_in_romfs,
            ]
            top = rel_in_romfs.parts[0].lower()
            if top == "gamedata" and len(rel_in_romfs.parts) >= 2:
                cands.append(self.van_gd.joinpath(*rel_in_romfs.parts[1:]))
            elif top == "msg" and len(rel_in_romfs.parts) >= 3:
                lang = rel_in_romfs.parts[1]
                sub_parts = rel_in_romfs.parts[2:]
                for root in (self.vanilla_root, self.van_gd.parent):
                    vmd = mp._find_vanilla_msg_dir(root, lang)
                    if vmd is not None:
                        cands.append(vmd.joinpath(*sub_parts))
                if self.van_item_msg_path is not None and self.van_item_msg_path.parent.name.lower() == lang.lower():
                    cands.append(self.van_item_msg_path.parent.joinpath(*sub_parts))
                if self.van_skill_msg_path is not None and self.van_skill_msg_path.parent.name.lower() == lang.lower():
                    cands.append(self.van_skill_msg_path.parent.joinpath(*sub_parts))
            for cand in cands:
                if self._same_fs_entry(dest, cand):
                    raise ValueError(f"{action_name}目标文件与原版基线指向同一文件 (可能是硬链接/符号链接): {dest}")

        if dest.exists():
            inodes = van_inodes if van_inodes is not None else self._vanilla_file_inodes()
            try:
                st = os.stat(dest)
                if (st.st_dev, st.st_ino) in inodes:
                    raise ValueError(f"{action_name}目标文件与原版基线指向同一文件 (可能是硬链接/符号链接): {dest}")
            except OSError:
                pass

    def _ensure_not_vanilla_target(self, target_dir: Path, action_name: str) -> None:
        van_gd = self.van_gd.resolve()
        van_root = van_gd.parent.resolve()
        dest_gd = mp._find_child_dir_ci(target_dir, "GameData") or (target_dir / "GameData")
        msg_dest = target_dir / "Msg" / "CNzh" / "Item.msbt.zst"
        skill_msg_dest = target_dir / "Msg" / "CNzh" / "Skill.msbt.zst"

        overlaps = (
            self._same_fs_entry(target_dir, van_root)
            or self._is_same_or_within_fs(target_dir, van_gd)
            or self._is_same_or_within_fs(dest_gd, van_gd)
            or self._same_fs_entry(dest_gd / "Item.bin", self.van_item_path)
            or self._same_fs_entry(dest_gd / "Legion.bin", self.van_legion_path)
            or self._same_fs_entry(dest_gd / "Skill.bin", self.van_skill_path)
            or (
                self.van_item_msg_path is not None
                and (
                    self._same_fs_entry(msg_dest, self.van_item_msg_path)
                    or self._is_same_or_within_fs(target_dir, self.van_item_msg_path.parent)
                )
            )
            or (
                self.van_skill_msg_path is not None
                and (
                    self._same_fs_entry(skill_msg_dest, self.van_skill_msg_path)
                    or self._is_same_or_within_fs(target_dir, self.van_skill_msg_path.parent)
                )
            )
        )
        if overlaps:
            raise ValueError(f"{action_name}目标目录不能指向或覆盖原版基线目录: {target_dir}")

    @staticmethod
    def _file_sha256_hex(path: Path) -> str | None:
        return msb.file_sha256_hex(path)

    @staticmethod
    def _build_msg_baseline_patch(
        doc: msbt.MsbtDocument | None,
        van_msgs: dict[str, str],
        van_msgs_plain: dict[str, str],
        van_arg_labels: set[str],
        van_arg_segments: dict[str, list[str | int]],
        base_msgs: dict[str, str],
        base_msgs_plain: dict[str, str],
        base_arg_labels: set[str],
        base_arg_segments: dict[str, list[str | int]],
        *,
        encode_args: bool = True,
        per_entry_args: bool = False,
    ) -> dict[str, Any] | None:
        if doc is None:
            return None
        if per_entry_args:
            return msbt.build_arg_diff_patch(
                van_msgs,
                van_arg_labels,
                van_arg_segments,
                base_msgs,
                base_arg_labels,
                base_arg_segments,
            )
        base_map = base_msgs if encode_args else base_msgs_plain
        van_map = van_msgs if encode_args else van_msgs_plain
        if base_map == van_map:
            return None
        added = {k: v for k, v in base_map.items() if k not in van_map}
        modified = {k: v for k, v in base_map.items() if k in van_map and van_map[k] != v}
        removed = [k for k in van_map if k not in base_map]
        if not (added or modified or removed):
            return None
        obj: dict[str, Any] = {"added": added, "modified": modified, "removed": removed}
        if encode_args:
            obj["encode_args"] = True
        return obj

    def _baseline_patch_obj(
        self,
        key: str,
        *,
        encode_args: bool = True,
        per_entry_args: bool = False,
    ) -> dict[str, Any] | None:
        if key == "gamedata:Item.bin":
            p = mp.build_bin_patch(self.van_bf, self.base_bf)
            return p if p.get("tables") else None
        if key == "gamedata:Legion.bin":
            if self.van_legion_bf is None or self.base_legion_bf is None:
                return None
            p = mp.build_bin_patch(self.van_legion_bf, self.base_legion_bf)
            return p if p.get("tables") else None
        if key == "gamedata:Skill.bin":
            if self.van_skill_bf is None or self.base_skill_bf is None:
                return None
            p = mp.build_bin_patch(self.van_skill_bf, self.base_skill_bf)
            return p if p.get("tables") else None
        if key == "msg:CNzh/Item.msbt.zst":
            return self._build_msg_baseline_patch(
                self.item_msg_doc,
                self._van_item_msgs,
                self._van_item_msgs_plain,
                self._van_item_arg_labels,
                self._van_item_arg_segments,
                self._base_item_msgs,
                self._base_item_msgs_plain,
                self._base_item_arg_labels,
                self._base_item_arg_segments,
                encode_args=encode_args,
                per_entry_args=per_entry_args,
            )
        if key == "msg:CNzh/Skill.msbt.zst":
            return self._build_msg_baseline_patch(
                self.skill_msg_doc,
                self._van_skill_msgs,
                self._van_skill_msgs_plain,
                self._van_skill_arg_labels,
                self._van_skill_arg_segments,
                self._base_skill_msgs,
                self._base_skill_msgs_plain,
                self._base_skill_arg_labels,
                self._base_skill_arg_segments,
                encode_args=encode_args,
                per_entry_args=per_entry_args,
            )
        return None

    @staticmethod
    def _canonical_patch_hash(key: str, patch_obj: dict[str, Any]) -> str:
        if key in ("msg:CNzh/Item.msbt.zst", "msg:CNzh/Skill.msbt.zst"):
            norm: dict[str, Any] = {
                "added": patch_obj.get("added", {}),
                "modified": patch_obj.get("modified", {}),
                "removed": sorted(patch_obj.get("removed", [])),
            }
            if isinstance(patch_obj.get("arg_labels"), list):
                norm["arg_labels"] = sorted(str(x) for x in patch_obj["arg_labels"])
                if isinstance(patch_obj.get("arg_segments"), dict):
                    norm["arg_segments"] = patch_obj["arg_segments"]
            else:
                norm["encode_args"] = bool(patch_obj.get("encode_args", False))
        else:
            norm = patch_obj
        raw = json.dumps(norm, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return _sha256_bytes(raw).hex()

    def _baseline_matches_disk_patch(self, key: str, patch_path: Path) -> bool:
        """Compare on-disk patch JSON against this session's loaded baseline semantically (order-independent)."""
        if not patch_path.is_file():
            return False
        try:
            disk_obj = json.loads(patch_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(disk_obj, dict):
            return False

        if key in ("gamedata:Item.bin", "gamedata:Legion.bin", "gamedata:Skill.bin"):
            base_patch = self._baseline_patch_obj(key)
            return base_patch is not None and disk_obj == base_patch
        if key in ("msg:CNzh/Item.msbt.zst", "msg:CNzh/Skill.msbt.zst"):
            has_arg_labels = isinstance(disk_obj.get("arg_labels"), list)
            want_args = bool(disk_obj.get("encode_args", False))
            base_msg = self._baseline_patch_obj(
                key,
                encode_args=want_args,
                per_entry_args=has_arg_labels,
            )
            if base_msg is None:
                return False
            if has_arg_labels:
                if set(str(x) for x in disk_obj.get("arg_labels", [])) != set(base_msg.get("arg_labels", [])):
                    return False
                if isinstance(disk_obj.get("arg_segments"), dict):
                    if disk_obj.get("arg_segments") != base_msg.get("arg_segments", {}):
                        return False
            return (
                disk_obj.get("added", {}) == base_msg.get("added", {})
                and disk_obj.get("modified", {}) == base_msg.get("modified", {})
                and set(disk_obj.get("removed", [])) == set(base_msg.get("removed", []))
            )
        return False

    def export_romfs(self, out_romfs_dir: Path, *, include_base_mod: bool = False) -> dict[str, int]:
        self._ensure_not_vanilla_target(out_romfs_dir, "导出 romfs")
        van_inodes = self._vanilla_file_inodes()

        planned_copies: list[tuple[Path, Path, Path]] = []
        if include_base_mod and self.mod_data_root and self.mod_data_root.is_dir():
            for src in sorted(self.mod_data_root.rglob("*")):
                if not src.is_file() or mp.is_macos_metadata(src.name):
                    continue
                if src.name.endswith(".plan") or src.name == "resources.bin":
                    continue
                rel = src.relative_to(self.mod_data_root)
                dest = out_romfs_dir / rel
                self._ensure_dest_not_vanilla_file(
                    dest, "导出 romfs", rel_in_romfs=rel, van_inodes=van_inodes,
                )
                planned_copies.append((src, dest, rel))

        dest_bin = out_romfs_dir / "GameData" / "Item.bin"
        dest_legion = out_romfs_dir / "GameData" / "Legion.bin"
        dest_skill = out_romfs_dir / "GameData" / "Skill.bin"
        dest_msg = out_romfs_dir / "Msg" / "CNzh" / "Item.msbt.zst"
        dest_skill_msg = out_romfs_dir / "Msg" / "CNzh" / "Skill.msbt.zst"

        write_legion = self.cur_legion_bf is not None and self._has_bin_diff(self.van_legion_bf, self.cur_legion_bf)
        write_skill = self.cur_skill_bf is not None and self._has_bin_diff(self.van_skill_bf, self.cur_skill_bf)
        write_msg = self.item_msg_doc is not None and self._msg_has_changes_vs_vanilla()
        write_skill_msg = self.skill_msg_doc is not None and self._skill_msg_has_changes_vs_vanilla()

        # Validate every actual write destination BEFORE touching disk (catches hardlinks/symlinks)
        self._ensure_dest_not_vanilla_file(
            dest_bin, "导出 romfs", rel_in_romfs=Path("GameData/Item.bin"), van_inodes=van_inodes,
        )
        if write_legion:
            self._ensure_dest_not_vanilla_file(
                dest_legion, "导出 romfs", rel_in_romfs=Path("GameData/Legion.bin"), van_inodes=van_inodes,
            )
        if write_skill:
            self._ensure_dest_not_vanilla_file(
                dest_skill, "导出 romfs", rel_in_romfs=Path("GameData/Skill.bin"), van_inodes=van_inodes,
            )
        if write_msg:
            self._ensure_dest_not_vanilla_file(
                dest_msg, "导出 romfs", rel_in_romfs=Path("Msg/CNzh/Item.msbt.zst"), van_inodes=van_inodes,
            )
        if write_skill_msg:
            self._ensure_dest_not_vanilla_file(
                dest_skill_msg, "导出 romfs", rel_in_romfs=Path("Msg/CNzh/Skill.msbt.zst"), van_inodes=van_inodes,
            )

        # Build unified write / copy / unlink / keep plan for GameData/*.bin BEFORE touching disk
        copied_bins = {rel.as_posix(): src for src, _dest, rel in planned_copies}
        out_gd_dir = out_romfs_dir / "GameData"
        prev_romfs_map = (
            self._exported_romfs_files.get(self._dir_fs_id(out_romfs_dir), {})
            if out_romfs_dir.is_dir()
            else {}
        )
        before_target_skill_keys: set[str] = set()
        if dest_skill.is_file():
            try:
                bt_sk = gb.read_bin(dest_skill).table("スキル")
                if bt_sk is not None:
                    before_target_skill_keys = {r.key for r in bt_sk.rows if r.key}
            except Exception:
                pass

        romfs_candidates: dict[str, gb.BinFile] = {}
        bin_actions: dict[str, str] = {}
        for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
            gd_rel = f"GameData/{fname}"
            target_bin_p = out_gd_dir / fname
            if fname == "Item.bin":
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_bf
                continue
            if fname == "Legion.bin" and write_legion and self.cur_legion_bf is not None:
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_legion_bf
                continue
            if fname == "Skill.bin" and write_skill and self.cur_skill_bf is not None:
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_skill_bf
                continue
            src_override = copied_bins.get(gd_rel)
            if src_override is not None and src_override.is_file():
                bin_actions[fname] = "copy"
                try:
                    romfs_candidates[fname] = gb.read_bin(src_override)
                except Exception:
                    pass
                continue
            will_unlink = (
                fname in ("Legion.bin", "Skill.bin")
                and (not include_base_mod)
                and gd_rel in prev_romfs_map
                and prev_romfs_map[gd_rel] is not None
                and target_bin_p.is_file()
                and self._file_sha256_hex(target_bin_p) == prev_romfs_map[gd_rel]
            )
            if will_unlink:
                bin_actions[fname] = "unlink"
                if fname == "Skill.bin" and self.van_skill_bf is not None:
                    romfs_candidates["Skill.bin"] = self.van_skill_bf
                elif fname == "Legion.bin" and self.van_legion_bf is not None:
                    romfs_candidates["Legion.bin"] = self.van_legion_bf
            elif target_bin_p.is_file():
                bin_actions[fname] = "keep"
                try:
                    romfs_candidates[fname] = gb.read_bin(target_bin_p)
                except Exception:
                    pass
            else:
                bin_actions[fname] = "absent"

        after_skill_bf = romfs_candidates.get("Skill.bin") or self.van_skill_bf
        after_target_skill_keys = (
            {r.key for r in after_skill_bf.table("スキル").rows if r.key}
            if (after_skill_bf is not None and after_skill_bf.table("スキル") is not None)
            else set()
        )
        extra_del_romfs = before_target_skill_keys - after_target_skill_keys
        if self._deleted_skill_ids or self._skill_dirty or extra_del_romfs:
            self._validate_deleted_skills_before_persist(
                candidate_bins=romfs_candidates,
                extra_deleted_sids=extra_del_romfs,
                allow_target_skill_keys=after_target_skill_keys,
            )

        out_romfs_dir.mkdir(parents=True, exist_ok=True)
        prev_exported = self._exported_romfs_files.setdefault(self._dir_fs_id(out_romfs_dir), {})
        counts = {"gamedata": 0, "msg": 0, "copied_mod_files": 0}
        for src, dest, _rel in planned_copies:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_copy = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
            try:
                shutil.copy2(src, tmp_copy)
                os.replace(tmp_copy, dest)
            finally:
                tmp_copy.unlink(missing_ok=True)
            counts["copied_mod_files"] += 1

        item_bytes = gb.write_bin(self.cur_bf)
        dest_bin.parent.mkdir(parents=True, exist_ok=True)
        dest_bin.write_bytes(item_bytes)
        prev_exported["GameData/Item.bin"] = _sha256_bytes(item_bytes).hex()
        counts["gamedata"] += 1

        if bin_actions["Legion.bin"] == "write" and self.cur_legion_bf is not None:
            legion_bytes = gb.write_bin(self.cur_legion_bf)
            dest_legion.write_bytes(legion_bytes)
            prev_exported["GameData/Legion.bin"] = _sha256_bytes(legion_bytes).hex()
            counts["gamedata"] += 1
        elif bin_actions["Legion.bin"] == "unlink":
            dest_legion.unlink(missing_ok=True)
            prev_exported.pop("GameData/Legion.bin", None)
        elif not include_base_mod and "GameData/Legion.bin" in prev_exported and bin_actions["Legion.bin"] != "copy":
            prev_exported["GameData/Legion.bin"] = None

        if bin_actions["Skill.bin"] == "write" and self.cur_skill_bf is not None:
            skill_bytes = gb.write_bin(self.cur_skill_bf)
            dest_skill.write_bytes(skill_bytes)
            prev_exported["GameData/Skill.bin"] = _sha256_bytes(skill_bytes).hex()
            counts["gamedata"] += 1
        elif bin_actions["Skill.bin"] == "unlink":
            dest_skill.unlink(missing_ok=True)
            prev_exported.pop("GameData/Skill.bin", None)
        elif not include_base_mod and "GameData/Skill.bin" in prev_exported and bin_actions["Skill.bin"] != "copy":
            prev_exported["GameData/Skill.bin"] = None

        if write_msg and self.item_msg_doc is not None:
            dest_msg.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self.item_msg_doc, str(dest_msg))
            prev_exported["Msg/CNzh/Item.msbt.zst"] = _sha256_bytes(dest_msg.read_bytes()).hex()
            counts["msg"] += 1
        elif not include_base_mod and "Msg/CNzh/Item.msbt.zst" in prev_exported:
            owned = prev_exported["Msg/CNzh/Item.msbt.zst"]
            if owned is not None and self._file_sha256_hex(dest_msg) == owned:
                dest_msg.unlink(missing_ok=True)
                prev_exported.pop("Msg/CNzh/Item.msbt.zst", None)
            else:
                prev_exported["Msg/CNzh/Item.msbt.zst"] = None

        if write_skill_msg and self.skill_msg_doc is not None:
            dest_skill_msg.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self.skill_msg_doc, str(dest_skill_msg))
            prev_exported["Msg/CNzh/Skill.msbt.zst"] = _sha256_bytes(dest_skill_msg.read_bytes()).hex()
            counts["msg"] += 1
        elif not include_base_mod and "Msg/CNzh/Skill.msbt.zst" in prev_exported:
            owned = prev_exported["Msg/CNzh/Skill.msbt.zst"]
            if owned is not None and self._file_sha256_hex(dest_skill_msg) == owned:
                dest_skill_msg.unlink(missing_ok=True)
                prev_exported.pop("Msg/CNzh/Skill.msbt.zst", None)
            else:
                prev_exported["Msg/CNzh/Skill.msbt.zst"] = None
        return counts

    def export_project(self, project_dir: Path, *, name: str | None = None) -> dict[str, Any]:
        self._ensure_not_vanilla_target(project_dir, "导出补丁工程")
        project_dir.mkdir(parents=True, exist_ok=True)

        with mp.project_export_lock(project_dir):
            # Read and validate existing mod.json BEFORE mutating any patch file
            manifest_path = project_dir / "mod.json"
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)
            manifest_exports: dict[str, str] = dict(existing.get("item_editor_exports", {}))
            manifest_tombstones: dict[str, str] = dict(existing.get("item_editor_tombstones", {}))
            proj_fs_id = self._dir_fs_id(project_dir)
            session_exports: dict[str, str | None] = self._exported_project_files.get(proj_fs_id, {})
            own_deleted: dict[str, str] = self._own_deleted_project_keys.get(proj_fs_id, {})

            item_patch_path = project_dir / "patches" / "gamedata" / "Item.bin.patch.json"
            legion_patch_path = project_dir / "patches" / "gamedata" / "Legion.bin.patch.json"
            skill_patch_path = project_dir / "patches" / "gamedata" / "Skill.bin.patch.json"
            msg_patch_path = project_dir / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json"
            skill_msg_patch_path = project_dir / "patches" / "msg" / "CNzh" / "Skill.msbt.zst.json"

            disowned_keys: set[str] = set()
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}

            def _read_disk(path: Path) -> tuple[bytes | None, str | None]:
                if not path.is_file():
                    return None, None
                raw = path.read_bytes()
                return raw, _sha256_bytes(raw).hex()

            def _can_replace_or_unlink(key: str, patch_path: Path, on_disk_sha: str | None) -> bool:
                if on_disk_sha is None:
                    return True
                if key in session_exports:
                    owned = session_exports[key]
                    if owned is not None and on_disk_sha == owned:
                        return True
                    disowned_keys.add(key)
                    return False
                if key in manifest_exports:
                    if on_disk_sha == manifest_exports[key] and self._baseline_matches_disk_patch(key, patch_path):
                        return True
                    disowned_keys.add(key)
                    return False
                # Allow safe takeover for semantically identical extract_mod_project patches
                if self._baseline_matches_disk_patch(key, patch_path):
                    return True
                disowned_keys.add(key)
                return False

            planned_writes: list[tuple[Path, bytes, str]] = []
            planned_unlinks: list[tuple[Path, str, str]] = []
            written_gd: list[str] = []
            removed_gd: set[str] = set()
            written_msg: list[str] = []
            removed_msg: set[str] = set()

            def _plan_entry(
                key: str,
                patch_path: Path,
                new_blob: bytes | None,
                manifest_name: str,
                written_list: list[str],
                removed_set: set[str],
            ) -> None:
                on_disk_raw, on_disk_sha = _read_disk(patch_path)
                if new_blob is not None:
                    new_sha = _sha256_bytes(new_blob).hex()
                    if on_disk_sha == new_sha:
                        written_list.append(manifest_name)
                        if key not in manifest_exports:
                            manifest_exports[key] = new_sha
                        manifest_tombstones.pop(key, None)
                        return
                    if on_disk_sha is None:
                        if key in session_exports:
                            raise ValueError(
                                f"目标补丁 {patch_path.name} 已被其他会话删除，为避免重新创建他人已移除的补丁已中止导出"
                            )
                        if key in manifest_tombstones:
                            base_has_diff = self._baseline_patch_obj(key, encode_args=True) is not None
                            if base_has_diff and own_deleted.get(key) != manifest_tombstones[key]:
                                raise ValueError(
                                    f"工程中的 {patch_path.name} 已被其他会话删除，当前会话持有旧基线差异；请先重载最新基线后再导出"
                                )
                    elif not _can_replace_or_unlink(key, patch_path, on_disk_sha):
                        raise ValueError(
                            f"目标补丁 {patch_path.name} 已被其他会话或版本修改，与当前会话基线不一致，为避免覆盖他人改动已中止导出"
                        )
                    manifest_tombstones.pop(key, None)
                    expected_originals[patch_path] = on_disk_raw
                    planned_writes.append((patch_path, new_blob, key))
                    written_list.append(manifest_name)
                elif on_disk_sha is not None and _can_replace_or_unlink(key, patch_path, on_disk_sha):
                    tomb_hash = ""
                    try:
                        assert on_disk_raw is not None
                        tomb_hash = self._canonical_patch_hash(key, json.loads(on_disk_raw.decode("utf-8")))
                    except Exception:
                        tomb_hash = on_disk_sha
                    tomb_token = f"{tomb_hash}:{uuid.uuid4().hex}"
                    expected_originals[patch_path] = on_disk_raw
                    planned_unlinks.append((patch_path, key, tomb_token))
                    removed_set.add(manifest_name)

            patch = mp.build_bin_patch(self.van_bf, self.cur_bf)
            _plan_entry(
                "gamedata:Item.bin",
                item_patch_path,
                json.dumps(patch, ensure_ascii=False, indent=2).encode("utf-8") if patch.get("tables") else None,
                "Item.bin",
                written_gd,
                removed_gd,
            )

            lpatch = (
                mp.build_bin_patch(self.van_legion_bf, self.cur_legion_bf)
                if (self.van_legion_bf is not None and self.cur_legion_bf is not None)
                else {}
            )
            _plan_entry(
                "gamedata:Legion.bin",
                legion_patch_path,
                json.dumps(lpatch, ensure_ascii=False, indent=2).encode("utf-8") if lpatch.get("tables") else None,
                "Legion.bin",
                written_gd,
                removed_gd,
            )

            spatch = (
                mp.build_bin_patch(self.van_skill_bf, self.cur_skill_bf)
                if (self.van_skill_bf is not None and self.cur_skill_bf is not None)
                else {}
            )
            _plan_entry(
                "gamedata:Skill.bin",
                skill_patch_path,
                json.dumps(spatch, ensure_ascii=False, indent=2).encode("utf-8") if spatch.get("tables") else None,
                "Skill.bin",
                written_gd,
                removed_gd,
            )

            msg_blob: bytes | None = None
            if self.item_msg_doc is not None and self._msg_has_changes_vs_vanilla():
                cur_texts, cur_arg_labels, cur_arg_segments = msbt.read_doc_arg_data(
                    self.item_msg_doc, replace_tilde=True,
                )
                msg_obj = msbt.build_arg_diff_patch(
                    self._van_item_msgs,
                    self._van_item_arg_labels,
                    self._van_item_arg_segments,
                    cur_texts,
                    cur_arg_labels,
                    cur_arg_segments,
                )
                if msg_obj is not None:
                    msg_blob = json.dumps(
                        msg_obj,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
            _plan_entry(
                "msg:CNzh/Item.msbt.zst",
                msg_patch_path,
                msg_blob,
                "CNzh/Item.msbt.zst",
                written_msg,
                removed_msg,
            )

            skill_msg_blob: bytes | None = None
            if self.skill_msg_doc is not None and self._skill_msg_has_changes_vs_vanilla():
                cur_stexts, cur_sarg_labels, cur_sarg_segments = msbt.read_doc_arg_data(
                    self.skill_msg_doc, replace_tilde=True,
                )
                smsg_obj = msbt.build_arg_diff_patch(
                    self._van_skill_msgs,
                    self._van_skill_arg_labels,
                    self._van_skill_arg_segments,
                    cur_stexts,
                    cur_sarg_labels,
                    cur_sarg_segments,
                )
                if smsg_obj is not None:
                    skill_msg_blob = json.dumps(
                        smsg_obj,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
            _plan_entry(
                "msg:CNzh/Skill.msbt.zst",
                skill_msg_patch_path,
                skill_msg_blob,
                "CNzh/Skill.msbt.zst",
                written_msg,
                removed_msg,
            )

            # Prepare updated manifest & validate all target paths BEFORE touching disk
            new_export_hashes: dict[str, str] = {}
            for _dest, blob, key in planned_writes:
                digest = _sha256_bytes(blob).hex()
                new_export_hashes[key] = digest
                manifest_exports[key] = digest
            for _dest, key, tomb_hash in planned_unlinks:
                manifest_exports.pop(key, None)
                manifest_tombstones[key] = tomb_hash

            gd_patches = [p for p in existing.get("gamedata_patches", []) if p not in removed_gd]
            for p in written_gd:
                if p not in gd_patches:
                    gd_patches.append(p)
            msg_patches = [p for p in existing.get("msg_patches", []) if p not in removed_msg]
            for p in written_msg:
                if p not in msg_patches:
                    msg_patches.append(p)

            manifest = msb.build_updated_manifest(
                existing,
                name=name,
                default_name="custom-item-mod",
                gd_patches=gd_patches,
                msg_patches=msg_patches,
                sort_patches=False,
            )
            if manifest_exports:
                manifest["item_editor_exports"] = manifest_exports
            else:
                manifest.pop("item_editor_exports", None)
            if manifest_tombstones:
                manifest["item_editor_tombstones"] = manifest_tombstones
            else:
                manifest.pop("item_editor_tombstones", None)
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

            van_inodes = self._vanilla_file_inodes()
            self._ensure_dest_not_vanilla_file(manifest_path, "导出补丁工程", van_inodes=van_inodes)
            for dest, _blob, _key in planned_writes:
                self._ensure_dest_not_vanilla_file(dest, "导出补丁工程", van_inodes=van_inodes)
            for dest, _key, _th in planned_unlinks:
                self._ensure_dest_not_vanilla_file(dest, "导出补丁工程", van_inodes=van_inodes)

            # Validate final candidate project bins against effective Skill.bin diff BEFORE committing
            before_sk_bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, "Skill.bin")
            before_proj_skill_keys = (
                {r.key for r in before_sk_bf.table("スキル").rows if r.key}
                if (before_sk_bf is not None and before_sk_bf.table("スキル") is not None)
                else set()
            )
            planned_write_keys = {key for _dest, _blob, key in planned_writes}
            planned_unlink_keys = {key for _dest, key, _th in planned_unlinks}
            proj_candidates: dict[str, gb.BinFile] = {}
            vanilla_fallbacks: dict[str, gb.BinFile | None] = {
                "Item.bin": self.van_bf,
                "Legion.bin": self.van_legion_bf,
                "Skill.bin": self.van_skill_bf,
            }
            for fname, cur_opt in (
                ("Item.bin", self.cur_bf),
                ("Legion.bin", self.cur_legion_bf),
                ("Skill.bin", self.cur_skill_bf),
                ("Person.bin", None),
                ("Growth.bin", None),
                ("Job.bin", None),
                ("Costume.bin", None),
            ):
                gk = f"gamedata:{fname}"
                gp = project_dir / "patches" / "gamedata" / f"{fname}.patch.json"
                if gk in planned_write_keys and cur_opt is not None:
                    proj_candidates[fname] = cur_opt
                elif gk not in planned_unlink_keys and gp.is_file():
                    van_p = self.van_gd / fname
                    if van_p.is_file():
                        try:
                            proj_candidates[fname] = mp.apply_bin_patch(
                                gb.read_bin(van_p), json.loads(gp.read_text(encoding="utf-8")),
                            )
                        except Exception:
                            pass
                elif (project_dir / "assets" / "romfs" / "GameData" / fname).is_file():
                    try:
                        proj_candidates[fname] = gb.read_bin(
                            project_dir / "assets" / "romfs" / "GameData" / fname,
                        )
                    except Exception:
                        pass
                elif fname in vanilla_fallbacks and vanilla_fallbacks[fname] is not None:
                    proj_candidates[fname] = vanilla_fallbacks[fname]

            after_sk_bf = proj_candidates.get("Skill.bin") or self.van_skill_bf
            after_proj_skill_keys = (
                {r.key for r in after_sk_bf.table("スキル").rows if r.key}
                if (after_sk_bf is not None and after_sk_bf.table("スキル") is not None)
                else set()
            )
            extra_del_proj = before_proj_skill_keys - after_proj_skill_keys
            if self._deleted_skill_ids or self._skill_dirty or extra_del_proj:
                self._validate_deleted_skills_before_persist(
                    candidate_bins=proj_candidates,
                    extra_deleted_sids=extra_del_proj,
                    allow_target_skill_keys=after_proj_skill_keys,
                )

            commit_writes = [(dest, blob) for dest, blob, _key in planned_writes] + [(manifest_path, manifest_bytes)]
            commit_unlinks = [dest for dest, _key, _th in planned_unlinks]
            mp.atomic_commit_files(commit_writes, commit_unlinks, expected_originals=expected_originals)

            prev_exported = self._exported_project_files.setdefault(proj_fs_id, {})
            own_del_map = self._own_deleted_project_keys.setdefault(proj_fs_id, {})
            for key, digest in new_export_hashes.items():
                prev_exported[key] = digest
                own_del_map.pop(key, None)
            for _dest, key, tomb_token in planned_unlinks:
                prev_exported.pop(key, None)
                own_del_map[key] = tomb_token
            for key in disowned_keys:
                prev_exported[key] = None
            return manifest

    def save_to_mod_dir(self, target_data_root: Path | None = None) -> dict[str, Any]:
        """Validate & save edited files back into the mod directory atomically under shared dir lock."""
        raw_target = target_data_root or self.mod_data_root
        if raw_target is None:
            raise ValueError("未加载可写 Mod 目录，请使用「导出 romfs/ Mod…」")
        data_root = mp.resolve_mod_data_root(Path(raw_target))
        self._ensure_not_vanilla_target(data_root, "保存回 Mod 目录")

        pack_root = self._detect_mod_pack_root(data_root)
        gd_dir = mp._find_child_dir_ci(data_root, "GameData") or (data_root / "GameData")

        with mp.project_export_lock(data_root):
            item_dest = gd_dir / "Item.bin"
            legion_dest = gd_dir / "Legion.bin"
            skill_dest = gd_dir / "Skill.bin"

            write_item = (
                self._item_dirty
                or not item_dest.is_file()
                or (pack_root is not None and not (gd_dir / "Item.bin.plan").is_file())
            )
            write_legion = self._legion_dirty and self.cur_legion_bf is not None
            write_skill = self._skill_dirty and self.cur_skill_bf is not None
            same_mod_root = (
                self.mod_data_root is not None
                and mp.resolve_mod_data_root(self.mod_data_root).resolve() == data_root.resolve()
            )

            # Check for external concurrent modifications on bins we are about to write and merge or abort
            candidate_write_bins: dict[str, gb.BinFile] = {}
            for rel, do_write, base_bf, cur_bf, dest_p in (
                ("Item.bin", write_item, self.base_bf, self.cur_bf, item_dest),
                ("Legion.bin", write_legion, self.base_legion_bf, self.cur_legion_bf, legion_dest),
                ("Skill.bin", write_skill, self.base_skill_bf, self.cur_skill_bf, skill_dest),
            ):
                if not do_write or cur_bf is None:
                    continue
                out_bf = cur_bf
                if same_mod_root and dest_p.is_file():
                    cur_disk_sha = self._file_sha256_hex(dest_p)
                    if cur_disk_sha != self._base_disk_sha.get(rel):
                        disk_bf = gb.read_bin(dest_p)
                        m_base = base_bf or cur_bf
                        merged_bytes, m_info = ma.merge_bin_three_way(m_base, disk_bf, cur_bf)
                        if m_info.get("conflicts"):
                            raise ValueError(
                                f"GameData/{rel} 已被其他会话修改且存在冲突，请先重新加载后再保存: {m_info['conflicts'][:3]}"
                            )
                        out_bf = gb.read_bin(merged_bytes)
                candidate_write_bins[rel] = out_bf

            # Build full post-save candidate snapshot of target gd_dir inside lock (written > target disk > vanilla)
            before_disk_skill_keys: set[str] = set()
            if skill_dest.is_file():
                try:
                    dt_sk = gb.read_bin(skill_dest).table("スキル")
                    if dt_sk is not None:
                        before_disk_skill_keys = {r.key for r in dt_sk.rows if r.key}
                except Exception:
                    pass

            vanilla_fallbacks: dict[str, gb.BinFile | None] = {
                "Item.bin": self.van_bf,
                "Legion.bin": self.van_legion_bf,
                "Skill.bin": self.van_skill_bf,
            }
            save_candidates: dict[str, gb.BinFile] = {}
            for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
                if fname in candidate_write_bins:
                    save_candidates[fname] = candidate_write_bins[fname]
                elif (gd_dir / fname).is_file():
                    try:
                        save_candidates[fname] = gb.read_bin(gd_dir / fname)
                    except Exception:
                        pass
                elif fname in vanilla_fallbacks and vanilla_fallbacks[fname] is not None:
                    save_candidates[fname] = vanilla_fallbacks[fname]

            final_skill_bf = save_candidates.get("Skill.bin") or self.van_skill_bf
            final_skill_keys = (
                {r.key for r in final_skill_bf.table("スキル").rows if r.key}
                if (final_skill_bf is not None and final_skill_bf.table("スキル") is not None)
                else set()
            )
            disk_removed_sids = before_disk_skill_keys - final_skill_keys
            if self._deleted_skill_ids or self._skill_dirty or disk_removed_sids:
                self._validate_deleted_skills_before_persist(
                    candidate_bins=save_candidates,
                    extra_deleted_sids=disk_removed_sids,
                    allow_target_skill_keys=final_skill_keys,
                )
            if candidate_write_bins:
                self._validate_saved_refs_against_target_skills(candidate_write_bins, final_skill_bf)

            staged: list[tuple[Path, bytes]] = []
            updated_files: list[str] = []

            item_bytes: bytes | None = None
            if "Item.bin" in candidate_write_bins:
                item_bytes = gb.write_bin(candidate_write_bins["Item.bin"])
                staged.append((item_dest, item_bytes))
                updated_files.append(str(item_dest))

            legion_bytes: bytes | None = None
            if "Legion.bin" in candidate_write_bins:
                legion_bytes = gb.write_bin(candidate_write_bins["Legion.bin"])
                staged.append((legion_dest, legion_bytes))
                updated_files.append(str(legion_dest))

            skill_bytes: bytes | None = None
            if "Skill.bin" in candidate_write_bins:
                skill_bytes = gb.write_bin(candidate_write_bins["Skill.bin"])
                staged.append((skill_dest, skill_bytes))
                updated_files.append(str(skill_dest))

            msg_bytes: bytes | None = None
            msg_dest = data_root / "Msg" / "CNzh" / "Item.msbt.zst"
            if self.item_msg_doc is not None and self._msg_dirty:
                import zstandard
                msg_bytes = zstandard.ZstdCompressor(level=19).compress(self.item_msg_doc.to_bytes())
                staged.append((msg_dest, msg_bytes))
                updated_files.append(str(msg_dest))

            skill_msg_bytes: bytes | None = None
            skill_msg_dest = data_root / "Msg" / "CNzh" / "Skill.msbt.zst"
            if self.skill_msg_doc is not None and self._skill_msg_dirty:
                import zstandard
                skill_msg_bytes = zstandard.ZstdCompressor(level=19).compress(self.skill_msg_doc.to_bytes())
                staged.append((skill_msg_dest, skill_msg_bytes))
                updated_files.append(str(skill_msg_dest))

            plan_synced = False
            if pack_root is not None:
                g0_writes = self._stage_g0_metadata(
                    pack_root,
                    data_root,
                    gd_dir=gd_dir,
                    item_dest=item_dest,
                    item_bytes=item_bytes,
                    legion_dest=legion_dest,
                    legion_bytes=legion_bytes,
                    skill_dest=skill_dest,
                    skill_bytes=skill_bytes,
                    msg_dest=msg_dest,
                    msg_bytes=msg_bytes,
                    skill_msg_dest=skill_msg_dest,
                    skill_msg_bytes=skill_msg_bytes,
                )
                staged.extend(g0_writes)
                plan_synced = True

            # Validate every staged destination against vanilla files (including hardlinks) BEFORE any write
            van_inodes = self._vanilla_file_inodes()
            for dest, _blob in staged:
                self._ensure_dest_not_vanilla_file(dest, "保存回 Mod 目录", van_inodes=van_inodes)

            # Phase A: write all temp files first; Phase B: back up & replace with full rollback
            msb.commit_staged_files_with_backup(staged)

            # Update baseline & cached hashes ONLY for files actually written
            if same_mod_root:
                self.mod_gd = gd_dir
            if item_bytes is not None:
                if candidate_write_bins["Item.bin"] is not self.cur_bf:
                    self.cur_bf = copy.deepcopy(candidate_write_bins["Item.bin"])
                    itbl = self.cur_bf.table("アイテム")
                    self._rows = {r.key: r for r in itbl.rows if r.key} if itbl else {}
                self.base_bf = copy.deepcopy(self.cur_bf)
                self._item_dirty = False
                self._deleted_item_ids.clear()
                self._removed_item_rows.clear()
                if same_mod_root:
                    self._base_disk_sha["Item.bin"] = _sha256_bytes(item_bytes).hex()
            if legion_bytes is not None:
                if candidate_write_bins["Legion.bin"] is not self.cur_legion_bf:
                    self.cur_legion_bf = copy.deepcopy(candidate_write_bins["Legion.bin"])
                self.base_legion_bf = copy.deepcopy(self.cur_legion_bf)
                self._legion_dirty = False
                if same_mod_root:
                    self._base_disk_sha["Legion.bin"] = _sha256_bytes(legion_bytes).hex()
            if skill_bytes is not None:
                if candidate_write_bins["Skill.bin"] is not self.cur_skill_bf:
                    self.cur_skill_bf = copy.deepcopy(candidate_write_bins["Skill.bin"])
                    stbl = self.cur_skill_bf.table("スキル")
                    self._skill_rows = {r.key: r for r in stbl.rows if r.key} if stbl else {}
                    self._rebuild_all_skills_list()
                self.base_skill_bf = copy.deepcopy(self.cur_skill_bf)
                self._rebuild_skill_baseline_maps()
                self._skill_dirty = False
                self._deleted_skill_ids.clear()
                if same_mod_root:
                    self._base_disk_sha["Skill.bin"] = _sha256_bytes(skill_bytes).hex()
            if self.item_msg_doc is not None and msg_bytes is not None:
                self._base_item_msgs = self._read_doc_texts(self.item_msg_doc)
                self._base_item_msgs_plain = self.item_msg_doc.get_texts(preserve_args=False)
                self._base_item_arg_labels = self.item_msg_doc.arg_labels()
                self._base_item_arg_segments = self._read_doc_arg_segments(self.item_msg_doc)
                self._msg_dirty = False
            if self.skill_msg_doc is not None and skill_msg_bytes is not None:
                self._base_skill_msgs = self._read_doc_texts(self.skill_msg_doc)
                self._base_skill_msgs_plain = self.skill_msg_doc.get_texts(preserve_args=False)
                self._base_skill_arg_labels = self.skill_msg_doc.arg_labels()
                self._base_skill_arg_segments = self._read_doc_arg_segments(self.skill_msg_doc)
                self._skill_msgs.update(self._base_skill_msgs)
                self._skill_msg_dirty = False
            self._rebuild_baseline_maps()
            if skill_bytes is not None or skill_msg_bytes is not None:
                self._rebuild_skill_origin_cache()
            self._session_rev += 1
            return {"files": updated_files, "g0_synced": plan_synced}

    def _stage_g0_metadata(
        self,
        pack_root: Path,
        data_root: Path,
        *,
        gd_dir: Path,
        item_dest: Path,
        item_bytes: bytes | None = None,
        legion_dest: Path,
        legion_bytes: bytes | None = None,
        skill_dest: Path,
        skill_bytes: bytes | None = None,
        msg_dest: Path,
        msg_bytes: bytes | None = None,
        skill_msg_dest: Path | None = None,
        skill_msg_bytes: bytes | None = None,
    ) -> list[tuple[Path, bytes]]:
        """Generate & validate .plan, resources.bin, and resource-manifest.json in memory."""
        bin_entries: list[tuple[str, Path, Path, bytes]] = []
        if item_bytes is not None:
            bin_entries.append(("GameData/Item.bin", self.van_item_path, item_dest, item_bytes))
        if legion_bytes is not None:
            bin_entries.append(("GameData/Legion.bin", self.van_legion_path, legion_dest, legion_bytes))
        if skill_bytes is not None:
            bin_entries.append(("GameData/Skill.bin", self.van_skill_path, skill_dest, skill_bytes))

        msg_entries: list[tuple[str, Path | None, Path, bytes, bytes | None]] = []
        if msg_bytes is not None:
            msg_entries.append(("Msg/CNzh/Item.msbt.zst", self.van_item_msg_path, msg_dest, msg_bytes, None))
        if skill_msg_bytes is not None and skill_msg_dest is not None:
            msg_entries.append(
                ("Msg/CNzh/Skill.msbt.zst", self.van_skill_msg_path, skill_msg_dest, skill_msg_bytes, None)
            )

        return msb.stage_g0_metadata(
            pack_root,
            data_root,
            bin_entries=bin_entries,
            msg_entries=msg_entries,
            enforce_native_compat=False,
            verify_manifest_paths=True,
        )
