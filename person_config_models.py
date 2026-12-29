"""person_config_models.py - Constants, pure helpers, and row-status dataclass for PersonConfigSession."""
from __future__ import annotations

from dataclasses import dataclass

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
    """Format a packed u32 color integer as `0xAABBGGRR` (little-endian RGBA in AssetTable.bin)."""
    return f"0x{(int(val) & 0xFFFFFFFF):08X}"


def parse_rgba_hex(text: str | int) -> int:
    """Parse hex/int color input into an unsigned 32-bit integer (`0xAABBGGRR`)."""
    if isinstance(text, int):
        return text & 0xFFFFFFFF
    s = str(text).strip()
    if not s:
        return 0
    if s.startswith("#"):
        s = "0x" + s[1:]
    return int(s, 0) & 0xFFFFFFFF


def abgr_u32_to_rgba(val: int | str) -> tuple[int, int, int, int]:
    """Unpack AssetTable little-endian u32 (`0xAABBGGRR`) into `(r, g, b, a)` bytes."""
    u = parse_rgba_hex(val)
    return (u & 0xFF, (u >> 8) & 0xFF, (u >> 16) & 0xFF, (u >> 24) & 0xFF)


def rgba_to_abgr_u32(r: int, g: int, b: int, a: int = 255) -> int:
    """Pack `(r, g, b, a)` bytes into AssetTable little-endian u32 (`0xAABBGGRR`)."""
    return ((a & 0xFF) << 24) | ((b & 0xFF) << 16) | ((g & 0xFF) << 8) | (r & 0xFF)


def abgr_u32_to_rgb_hex(val: int | str) -> str:
    """Convert packed AssetTable color (`0xAABBGGRR`) to Tk `#RRGGBB` color string."""
    r, g, b, _a = abgr_u32_to_rgba(val)
    return f"#{r:02X}{g:02X}{b:02X}"


@dataclass(frozen=True)
class PersonRowStatus:
    pid: str
    origin_status: str  # "vanilla" | "mod_modified" | "mod_added"
    unsaved: bool
    has_serial: bool
    serial: int
