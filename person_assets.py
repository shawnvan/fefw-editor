"""person_assets.py - Face*.arc.zst cloning/merging & Spine 2D portrait staging for PersonConfigSession."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import merge_adapters as ma

FACE_ARC_RELS: tuple[str, ...] = (
    "Layout/Textures/Face.arc.zst",
    "Layout/Textures/Face0.arc.zst",
    "Layout/Textures/Face1.arc.zst",
    "Layout/Textures/Face2.arc.zst",
    "Layout/Textures/Face3.arc.zst",
)


class SharedSpinePortraitError(ValueError):
    """Raised when importing a Spine portrait prefix shared by other characters without explicit confirmation."""

    def __init__(self, face_id: str, shared_pids: list[str]) -> None:
        self.face_id = face_id
        self.shared_pids = list(shared_pids)
        sample = ", ".join(self.shared_pids[:6])
        more = f" 等共 {len(self.shared_pids)} 名角色" if len(self.shared_pids) > 6 else ""
        super().__init__(
            f"Spine 立绘前缀「{face_id}」正被其他角色共享（{sample}{more}），"
            "已阻止静默覆盖；请使用独立前缀目录，或显式确认覆盖全部共享角色。"
        )


def _collect_unique_romfs_roots(*candidates: Path | None) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        if cand is None or not cand.is_dir():
            continue
        for sub in (cand, cand / "romfs"):
            if not sub.is_dir():
                continue
            try:
                rp = sub.resolve()
            except OSError:
                rp = sub
            if rp not in seen:
                seen.add(rp)
                roots.append(sub)
    return roots


class PersonPortraitAssetMixin:
    """RomFS/Face*.arc.zst/Spine portrait helpers mixed into PersonConfigSession."""

    def _refresh_existing_mod_face_arcs(self) -> None:
        self.existing_mod_face_arcs.clear()
        if self.mod_data_root is None:
            return
        tex_root = self.mod_data_root / "Layout" / "Textures"
        if not tex_root.is_dir():
            return
        for fname in ("Face.arc.zst", "Face0.arc.zst", "Face1.arc.zst", "Face2.arc.zst", "Face3.arc.zst"):
            p = tex_root / fname
            if p.is_file():
                self.existing_mod_face_arcs[f"Layout/Textures/{fname}"] = p

    @staticmethod
    def _normalize_romfs_root(path: Path | str | None) -> Path | None:
        if not path:
            return None
        p = Path(path)
        if not p.exists():
            return None
        for cand in (p, p / "romfs", p / "g0-data"):
            if cand.is_dir() and (
                (cand / "Layout" / "Textures").is_dir()
                or (cand / "UI" / "Face").is_dir()
                or (cand / "GameData").is_dir()
            ):
                return cand
        return p if p.is_dir() else None

    def set_romfs_root(self, romfs_root: Path | str | None) -> None:
        """Set or clear the external RomFS root used to clone Face*.arc.zst textures for forked FIDs."""
        self.romfs_root = self._normalize_romfs_root(romfs_root)

    def resolve_face_arc_fallback_fid(self, pid: str, fid_key: str) -> str:
        """Return source FID to fall back to when a newly forked FID has no texture yet in `Face*.arc.zst`."""
        fid_norm = fid_key if fid_key.startswith("FID_") else (f"FID_{fid_key}" if fid_key else "")
        if not fid_norm:
            return ""
        src = self.forked_fid_sources.get(fid_norm, "")
        if src and src != fid_norm:
            return src
        return ""

    def find_persons_using_face_prefix(self, face_prefix: str) -> list[str]:
        """Return all character PIDs whose primary `容姿情報` loads the given Spine `UI/Face/<face_prefix>/` bundle."""
        pref = str(face_prefix or "").strip()
        if not pref:
            return []
        matching_fids: set[str] = set()
        for r in self.asset_appearance_table().rows:
            f_val = str(r.values.get("フェイス", "")).strip()
            if f_val and (f_val == pref or f_val.startswith(f"{pref}_")):
                matching_fids.add(r.key)
        if not matching_fids:
            return []
        fid_map = self.person_fid_map()
        return [
            r.key
            for r in self.person_table().rows
            if r.key and fid_map.get(r.key) in matching_fids
        ]

    @staticmethod
    def detect_spine_dir_face_id(src_dir: Path) -> str:
        """Detect the native Spine bundle prefix from `<dir>/*.spdb` (or folder name fallback)."""
        p = Path(src_dir)
        if p.is_dir():
            spdb_files = sorted(
                f for f in p.iterdir()
                if f.is_file() and f.suffix == ".spdb" and not f.name.startswith("._")
            )
            if len(spdb_files) == 1:
                return spdb_files[0].stem
            for f in spdb_files:
                if f.stem == p.name:
                    return f.stem
            if spdb_files:
                return spdb_files[0].stem
        return p.name

    def import_spine_portrait(self, face_id: str, src_dir: Path) -> dict[str, Any]:
        """Validate a Spine 4.1.x portrait folder and stage it for export/save."""
        info = ma.validate_spine_portrait_dir(Path(src_dir), expected_face_id=face_id)
        self.staged_portraits[face_id] = Path(src_dir)
        return info

    def import_spine_portrait_for_person(
        self,
        pid: str,
        src_dir: Path,
        *,
        face_id: str | None = None,
        allow_shared_overwrite: bool = False,
    ) -> dict[str, Any]:
        """Import a Spine portrait folder for `pid` with shared-prefix protection and FID isolation."""
        if self.find_person_row(pid) is None:
            raise KeyError(f"未找到角色: {pid}")
        src_path = Path(src_dir)
        target_face_id = (face_id or self.detect_spine_dir_face_id(src_path)).strip()
        if not target_face_id:
            raise ValueError("无法确定 Spine 立绘目录前缀名")

        info = ma.validate_spine_portrait_dir(src_path, expected_face_id=target_face_id)

        sharers = [p for p in self.find_persons_using_face_prefix(target_face_id) if p != pid]
        if sharers and not allow_shared_overwrite:
            raise SharedSpinePortraitError(target_face_id, sharers)

        asum = self.linked_asset_summary(pid)
        cur_face_val = str(asum.get("face_id", "")).strip()
        cur_matches_target = (cur_face_val == target_face_id) or cur_face_val.startswith(f"{target_face_id}_")
        if not cur_matches_target:
            self.update_asset_appearance(pid, {}, {"フェイス": target_face_id})

        self.staged_portraits[target_face_id] = src_path
        info["shared_pids"] = sharers
        return info

    def _face_arc_search_roots(self, existing_out_root: Path | None = None) -> list[Path]:
        return _collect_unique_romfs_roots(
            existing_out_root,
            self.mod_data_root,
            self.romfs_root,
            self.van_root,
            self.van_gd.parent if self.van_gd is not None else None,
        )

    def _build_forked_face_arc_writes(
        self,
        out_root: Path,
        *,
        carry_existing_mod_arcs: bool = True,
    ) -> tuple[list[tuple[Path, bytes]], int, list[str]]:
        """Merge source Mod & target `Face*.arc.zst` packs and clone source FID textures for newly forked FIDs."""
        active_fids = {r.key for r in self.asset_appearance_table().rows if r.key}
        active_forks = {
            new_fid: src_fid
            for new_fid, src_fid in self.forked_fid_sources.items()
            if new_fid in active_fids and src_fid and src_fid != new_fid
        }
        existing_mod_arcs = (
            {k: v for k, v in self.existing_mod_face_arcs.items() if v.is_file()}
            if carry_existing_mod_arcs
            else {}
        )
        if not active_forks and not existing_mod_arcs:
            return [], 0, []

        import zstandard
        dctx = zstandard.ZstdDecompressor()
        cctx = zstandard.ZstdCompressor(level=3)

        writes: list[tuple[Path, bytes]] = []
        warnings: list[str] = []
        missing_arcs: list[str] = []
        found_arcs: list[str] = []
        covered_pairs: set[tuple[str, str]] = set()
        arc_checked_base: set[str] = set()
        found_any_arc = False

        base_search_roots = _collect_unique_romfs_roots(
            self.romfs_root,
            self.van_root,
            self.van_gd.parent if self.van_gd is not None else None,
        )

        def _same_path(a: Path, b: Path) -> bool:
            try:
                return a.resolve() == b.resolve()
            except OSError:
                return a == b

        def _find_base_arc(arc_rel: str, exclude: tuple[Path | None, ...]) -> Path | None:
            for r in base_search_roots:
                c = r / arc_rel
                if c.is_file() and not any(ex is not None and _same_path(c, ex) for ex in exclude):
                    return c
            return None

        def _clone_forks_into_parsed(
            arc_rel: str,
            parsed: dict[str, Any],
            *,
            base_bntx_bytes: bytes | None,
            base_arc_exclude: tuple[Path | None, ...],
        ) -> bool:
            tex_by_name = {t["name"]: t for t in parsed["textures"]}
            base_tex_map: dict[str, dict[str, Any]] | None = None
            base_loaded = False
            added_any = False

            def _get_base_tex_map() -> dict[str, dict[str, Any]]:
                nonlocal base_tex_map, base_loaded
                if base_loaded:
                    return base_tex_map or {}
                base_loaded = True
                raw_bntx = base_bntx_bytes
                if raw_bntx is None:
                    b_arc = _find_base_arc(arc_rel, base_arc_exclude)
                    if b_arc is not None:
                        try:
                            b_sarc = ma.parse_sarc(dctx.decompress(b_arc.read_bytes()))
                            bk = next((k for k in b_sarc if k.lower().endswith(".bntx")), None)
                            if bk is not None:
                                raw_bntx = b_sarc[bk]
                        except Exception:
                            raw_bntx = None
                if raw_bntx is not None:
                    arc_checked_base.add(arc_rel)
                    bp = ma.parse_bntx(raw_bntx)
                    base_tex_map = {t["name"]: t for t in bp["textures"]}
                else:
                    base_tex_map = {}
                return base_tex_map

            for new_fid, src_fid in active_forks.items():
                if new_fid in tex_by_name:
                    covered_pairs.add((arc_rel, new_fid))
                    continue
                src_tex = tex_by_name.get(src_fid)
                if src_tex is None:
                    src_tex = _get_base_tex_map().get(src_fid)
                if src_tex is None:
                    continue
                cloned = dict(src_tex)
                cloned["name"] = new_fid
                parsed["textures"].append(cloned)
                tex_by_name[new_fid] = cloned
                covered_pairs.add((arc_rel, new_fid))
                added_any = True
            return added_any

        for arc_rel in FACE_ARC_RELS:
            dest = out_root / arc_rel
            dest_exists = dest.is_file()
            mod_src = existing_mod_arcs.get(arc_rel)
            mod_is_dest = bool(dest_exists and mod_src is not None and _same_path(dest, mod_src))

            # Case 1: Both target and source Mod have distinct Face*.arc.zst -> 3-way BNTX merge preserving both
            if dest_exists and mod_src is not None and not mod_is_dest:
                found_any_arc = True
                found_arcs.append(arc_rel)
                dest_raw = dest.read_bytes()
                mod_raw = mod_src.read_bytes()
                if not active_forks and dest_raw == mod_raw:
                    continue
                try:
                    dest_sarc = ma.parse_sarc(dctx.decompress(dest_raw))
                    mod_sarc = ma.parse_sarc(dctx.decompress(mod_raw))
                except Exception as exc:
                    warnings.append(f"读取 {arc_rel} 失败，未能合并头像包: {exc}")
                    continue
                bntx_key = next((k for k in dest_sarc if k.lower().endswith(".bntx")), None)
                mod_bntx_key = next((k for k in mod_sarc if k.lower().endswith(".bntx")), None)
                if bntx_key is None or mod_bntx_key is None:
                    warnings.append(f"{arc_rel} 内未找到 BNTX 贴图容器")
                    continue

                base_bntx: bytes | None = None
                base_arc = _find_base_arc(arc_rel, (dest, mod_src))
                if base_arc is not None:
                    try:
                        base_sarc = ma.parse_sarc(dctx.decompress(base_arc.read_bytes()))
                        bk = next((k for k in base_sarc if k.lower().endswith(".bntx")), None)
                        if bk is not None:
                            base_bntx = base_sarc[bk]
                    except Exception:
                        base_bntx = None

                merged_bntx, m_info = ma.merge_bntx(base_bntx, dest_sarc[bntx_key], mod_sarc[mod_bntx_key])
                if m_info["conflicts"]:
                    warnings.append(
                        f"{Path(arc_rel).name} 中存在同名但内容不同的头像贴图冲突，已保留目标目录版本: "
                        f"{', '.join(m_info['conflicts'][:5])}"
                    )
                arc_modified = bool(m_info["added"] or m_info["updated"])
                if active_forks:
                    parsed = ma.parse_bntx(merged_bntx)
                    if _clone_forks_into_parsed(
                        arc_rel,
                        parsed,
                        base_bntx_bytes=base_bntx,
                        base_arc_exclude=(dest, mod_src),
                    ):
                        merged_bntx = ma.build_bntx(parsed)
                        arc_modified = True
                if arc_modified:
                    dest_sarc[bntx_key] = merged_bntx
                    writes.append((dest, cctx.compress(ma.build_sarc(dest_sarc))))
                continue

            # Case 2: No active forks -> only carry source Mod archive if target doesn't exist yet
            if not active_forks:
                if mod_src is not None and not mod_is_dest:
                    writes.append((dest, mod_src.read_bytes()))
                continue

            # Case 3: Active forks with a single source (dest, mod_src, or RomFS/vanilla base)
            src_arc: Path | None = None
            src_is_base = False
            if dest_exists:
                src_arc = dest
            elif mod_src is not None:
                src_arc = mod_src
            else:
                src_arc = _find_base_arc(arc_rel, ())
                src_is_base = src_arc is not None
            if src_arc is None:
                missing_arcs.append(Path(arc_rel).name)
                continue
            found_any_arc = True
            found_arcs.append(arc_rel)
            if src_is_base:
                arc_checked_base.add(arc_rel)
            try:
                sarc_entries = ma.parse_sarc(dctx.decompress(src_arc.read_bytes()))
            except Exception as exc:
                warnings.append(f"读取 {arc_rel} 失败，未能补齐独立容姿头像: {exc}")
                continue
            bntx_key = next((k for k in sarc_entries if k.lower().endswith(".bntx")), None)
            if bntx_key is None:
                warnings.append(f"{arc_rel} 内未找到 BNTX 贴图容器")
                continue
            parsed = ma.parse_bntx(sarc_entries[bntx_key])
            arc_modified = _clone_forks_into_parsed(
                arc_rel,
                parsed,
                base_bntx_bytes=None,
                base_arc_exclude=(src_arc,),
            )
            if arc_modified:
                sarc_entries[bntx_key] = ma.build_bntx(parsed)
                writes.append((dest, cctx.compress(ma.build_sarc(sarc_entries))))
            elif (not dest_exists) and mod_src is not None:
                writes.append((dest, mod_src.read_bytes()))

        if active_forks:
            if not found_any_arc:
                pairs = "、".join(f"{nf}←{sf}" for nf, sf in sorted(active_forks.items())[:5])
                warnings.append(
                    f"未找到游戏头像包 (Layout/Textures/Face*.arc.zst)，无法为独立容姿 ({pairs}) 自动补齐头像贴图；"
                    "请在「设置游戏素材目录 (RomFS)…」中选择含 Layout/Textures 的目录后重新导出。"
                )
            else:
                if missing_arcs:
                    warnings.append(f"部分头像包未找到，对应表情贴图未补齐: {', '.join(missing_arcs)}")
                core_arcs = {"Layout/Textures/Face.arc.zst", "Layout/Textures/Face1.arc.zst"}
                expr_arcs = {
                    "Layout/Textures/Face0.arc.zst",
                    "Layout/Textures/Face2.arc.zst",
                    "Layout/Textures/Face3.arc.zst",
                }
                for new_fid, src_fid in sorted(active_forks.items()):
                    covered_for_fid = [a for a in found_arcs if (a, new_fid) in covered_pairs]
                    if not covered_for_fid:
                        warnings.append(
                            f"头像包中未找到源容姿 {src_fid} 的贴图，未能为 {new_fid} 复制头像（游戏内可能缺少或回退头像）。"
                        )
                        continue
                    has_any_expr = any(a in expr_arcs for a in covered_for_fid)
                    missing_for_fid = [
                        Path(a).name
                        for a in found_arcs
                        if (a, new_fid) not in covered_pairs
                        and (a in core_arcs or has_any_expr or a not in arc_checked_base)
                    ]
                    if missing_for_fid:
                        warnings.append(
                            f"以下头像包中未找到源容姿 {src_fid} 的贴图，未能为 {new_fid} 补齐对应表情: "
                            f"{', '.join(missing_for_fid)}"
                        )

        return writes, len(writes), warnings
