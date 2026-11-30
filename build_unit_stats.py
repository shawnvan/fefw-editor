"""Build unit_stats.json from dumped GameData (Person.bin and Job.bin)."""

import argparse
import json
import struct
from pathlib import Path

from build_item_stack import fnv1_64_low32, raw_rows_of

STAT_FIELDS = ["HP", "力", "魔力", "技", "速さ", "幸運", "守備", "魔防", "魅力"]
EXTRA_FIELDS = ["視界", "移動"]


def _read_vec(data: bytes, offset: int, fields: dict, suffix: str, names: list[str]) -> list[int]:
    out = []
    for name in names:
        ft, _, foff = fields[name + suffix]
        fmt = "<h" if ft == "s16" else "<b"
        out.append(struct.unpack_from(fmt, data, offset + foff)[0])
    return out


def extract_persons(path: Path) -> dict[str, dict]:
    data = path.read_bytes()
    persons: dict[str, dict] = {}
    for key, offset, fields in raw_rows_of(data, keep_duplicate_fields=True):
        if not key.startswith("PID_") or key == "PID_無し":
            continue
        base = _read_vec(data, offset, fields, "", STAT_FIELDS)
        growth = _read_vec(data, offset, fields, "#5", STAT_FIELDS)
        cap = _read_vec(data, offset, fields, "#6", STAT_FIELDS)
        extra_base = _read_vec(data, offset, fields, "", EXTRA_FIELDS)
        if not any(base) and not any(growth) and all(c == 99 for c in cap):
            continue
        entry: dict = {
            "base": base,
            "growth": growth,
        }
        if any(c != 99 for c in cap):
            entry["cap"] = cap
        if any(extra_base):
            entry["vision"] = extra_base[0]
            entry["move"] = extra_base[1]
        persons[f"{fnv1_64_low32(key):08x}"] = entry
    return persons


def extract_jobs(path: Path) -> dict[str, dict]:
    data = path.read_bytes()
    jobs: dict[str, dict] = {}
    for key, offset, fields in raw_rows_of(data, keep_duplicate_fields=True):
        if not key.startswith("JID_") or key == "JID_無し":
            continue
        base = _read_vec(data, offset, fields, "", STAT_FIELDS)
        mod = _read_vec(data, offset, fields, "#2", STAT_FIELDS)
        cap = _read_vec(data, offset, fields, "#3", STAT_FIELDS)
        growth = _read_vec(data, offset, fields, "#5", STAT_FIELDS)
        extra_base = _read_vec(data, offset, fields, "", EXTRA_FIELDS)
        extra_mod = _read_vec(data, offset, fields, "#2", EXTRA_FIELDS)
        entry: dict = {
            "base": base,
            "mod": mod,
            "growth": growth,
            "vision": extra_base[0] + extra_mod[0],
            "move": extra_base[1] + extra_mod[1],
        }
        if any(c != 99 for c in cap):
            entry["cap"] = cap
        jobs[f"{fnv1_64_low32(key):08x}"] = entry
    return jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_data", type=Path)
    args = parser.parse_args()
    person_path = args.game_data / "Person.bin"
    job_path = args.game_data / "Job.bin"
    if not person_path.is_file() or not job_path.is_file():
        parser.error(f"Missing Person.bin or Job.bin in {args.game_data}")

    catalogue = {
        "persons": extract_persons(person_path),
        "jobs": extract_jobs(job_path),
    }
    output = Path(__file__).with_name("unit_stats.json")
    with output.open("w", encoding="utf-8") as stream:
        json.dump(catalogue, stream, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(catalogue['persons'])} persons, {len(catalogue['jobs'])} jobs -> {output.name}")


if __name__ == "__main__":
    main()
