"""fefw_core.py - the FEFW id hashes.

Items, skills, jobs and people in GameData are keyed by the 32-bit hash of
their id string.  `id_hash` is the one thing the Mod Workbench, `mod_tool.py`
and the `build_*` catalogue scripts share with the save editor, which lives on
the `main` branch with the rest of the save-format engine.
"""
from __future__ import annotations


# --------------------------------------------------------------------------
# hashing
# --------------------------------------------------------------------------
def fnv1_32(data: bytes) -> int:
    h = 0x811C9DC5
    for b in data:
        h = ((h * 0x01000193) & 0xFFFFFFFF) ^ b
    return h


def fnv1_64(data: bytes) -> int:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF) ^ b
    return h


def id_hash(key: str) -> int:
    return fnv1_64(key.encode("utf-8")) & 0xFFFFFFFF
