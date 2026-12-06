"""Unit total stats, growth rates, and stat cap calculations from unit_stats.json."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from fefw_core import id_hash

CATALOG_PATH = Path(__file__).with_name("unit_stats.json")
DEFAULT_CAPS = [99] * 9
ZERO_VEC = [0] * 9
MOVE_MAX = 16
QUICK_RESET_MOVE = 8

_CACHE: dict | None = None


def _load_catalog() -> dict:
    global _CACHE
    if _CACHE is None:
        if CATALOG_PATH.is_file():
            with CATALOG_PATH.open("r", encoding="utf-8") as stream:
                _CACHE = json.load(stream)
        else:
            _CACHE = {"persons": {}, "jobs": {}}
    return _CACHE


def _person_key(pid: str | int | None) -> str:
    if isinstance(pid, int):
        return f"{pid & 0xFFFFFFFF:08x}"
    if isinstance(pid, str) and pid:
        return f"{id_hash(pid):08x}"
    return ""


def _job_key(job_hash: int | str | None) -> str:
    if isinstance(job_hash, int):
        return f"{job_hash & 0xFFFFFFFF:08x}"
    if isinstance(job_hash, str) and job_hash:
        return f"{id_hash(job_hash):08x}"
    return ""


@dataclass(frozen=True)
class StatBreakdown:
    """Computed breakdown for a single stat (index 0..8)."""

    base: int
    gained: int
    job_mod: int
    cap: int
    personal_total: int
    total: int
    over_cap: bool
    at_cap: bool
    person_growth: int
    job_growth: int
    total_growth: int


@dataclass(frozen=True)
class UnitStatPreview:
    """Full stat, growth, cap, and movement preview for one unit."""

    stats: list[StatBreakdown]
    move: int | None
    vision: int | None
    has_person: bool
    has_job: bool
    base_move: int | None = None
    move_gain: int = 0


def estimate_unit_stats(
    pid: str | int | None,
    job_hash: int | str | None,
    gained_stats: list[int] | tuple[int, ...],
    move_gain: int = 0,
) -> UnitStatPreview:
    """Compute estimated total stats, growth rates, and caps for a unit."""
    cat = _load_catalog()
    p_entry = cat["persons"].get(_person_key(pid))
    j_entry = cat["jobs"].get(_job_key(job_hash))

    p_base = p_entry["base"] if p_entry else ZERO_VEC
    j_base = j_entry["base"] if j_entry else ZERO_VEC
    use_job_base = not p_entry or not any(p_base)
    bases = j_base if use_job_base else p_base

    p_caps = p_entry.get("cap", DEFAULT_CAPS) if p_entry else DEFAULT_CAPS
    j_caps = j_entry.get("cap", DEFAULT_CAPS) if j_entry else DEFAULT_CAPS
    j_mods = j_entry["mod"] if j_entry else ZERO_VEC
    p_growths = p_entry["growth"] if p_entry else ZERO_VEC
    j_growths = j_entry["growth"] if j_entry else ZERO_VEC

    rows: list[StatBreakdown] = []
    for i in range(9):
        base = bases[i]
        gained = int(gained_stats[i]) if i < len(gained_stats) else 0
        job_mod = j_mods[i]
        cap = max(p_caps[i], j_caps[i]) if j_caps[i] != 99 else p_caps[i]
        raw_personal = base + gained
        personal_total = min(cap, raw_personal) if cap > 0 else raw_personal
        total = personal_total + job_mod
        pg = p_growths[i]
        jg = j_growths[i]
        rows.append(StatBreakdown(
            base=base,
            gained=gained,
            job_mod=job_mod,
            cap=cap,
            personal_total=personal_total,
            total=total,
            over_cap=raw_personal > cap,
            at_cap=raw_personal >= cap,
            person_growth=pg,
            job_growth=jg,
            total_growth=pg + jg,
        ))

    base_move = None
    move = None
    vision = None
    gain = int(move_gain)
    if j_entry is not None:
        base_move = j_entry.get("move", 0) + (p_entry.get("move", 0) if p_entry else 0)
        move = base_move + gain
        vision = j_entry.get("vision", 0) + (p_entry.get("vision", 0) if p_entry else 0)

    return UnitStatPreview(
        stats=rows,
        move=move,
        vision=vision,
        has_person=p_entry is not None,
        has_job=j_entry is not None,
        base_move=base_move,
        move_gain=gain,
    )


def catalog_available() -> bool:
    """Return True if unit_stats.json loaded non-empty person and job tables."""
    cat = _load_catalog()
    return bool(cat.get("persons")) and bool(cat.get("jobs"))


def can_fill_caps(pid: str | int | None, job_hash: int | str | None) -> bool:
    """Return True if the catalog is available and has both person and job data."""
    if not catalog_available():
        return False
    cat = _load_catalog()
    return (_person_key(pid) in cat["persons"]) and (_job_key(job_hash) in cat["jobs"])


def max_gained_for_cap(pid: str | int | None, job_hash: int | str | None, stat_index: int) -> int:
    """Return the gained-stat value that reaches the personal cap without overflow."""
    preview = estimate_unit_stats(pid, job_hash, ZERO_VEC)
    row = preview.stats[stat_index]
    return max(0, row.cap - row.base)


def assess_target_move_gain(
    pid: str | int | None,
    job_hash: int | str | None,
    current_gain: int,
    target_move: int = QUICK_RESET_MOVE,
    *,
    raise_only: bool = True,
) -> tuple[str, int | None]:
    """Assess permanent move gain adjustment toward `target_move` (0..MOVE_MAX).

    When ``raise_only`` is True, returns ``("ok", None)`` if current movement
    already meets ``target_move``. When False, adjusts toward ``target_move``
    while keeping the permanent bonus non-negative (so base movement is the
    lower bound). Returns ``("unknown", None)`` when job movement data is
    missing from the catalog.
    """
    if not 0 <= target_move <= MOVE_MAX:
        raise ValueError(f"target_move must be within 0..{MOVE_MAX}, got {target_move}")
    preview = estimate_unit_stats(pid, job_hash, ZERO_VEC, current_gain)
    if preview.base_move is None or preview.move is None:
        return "unknown", None
    if raise_only and preview.move >= target_move:
        return "ok", None
    target_gain = max(0, target_move - preview.base_move)
    if target_gain == preview.move_gain:
        return "ok", None
    return "update", target_gain


def assess_min_move_gain(
    pid: str | int | None,
    job_hash: int | str | None,
    current_gain: int,
    min_move: int = QUICK_RESET_MOVE,
) -> tuple[str, int | None]:
    """Assess move adjustment toward `min_move` (0..MOVE_MAX).

    Returns ``("update", gain)`` when a new permanent move gain should be written,
    ``("ok", None)`` when current movement already meets ``min_move``, or
    ``("unknown", None)`` when job movement data is missing from the catalog.
    Raises ``ValueError`` if ``min_move`` is outside ``0..MOVE_MAX``.
    """
    if not 0 <= min_move <= MOVE_MAX:
        raise ValueError(f"min_move must be within 0..{MOVE_MAX}, got {min_move}")
    return assess_target_move_gain(
        pid, job_hash, current_gain, min_move, raise_only=True
    )
