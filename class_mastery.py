"""Class EXP needed to master each class (Classes page, "Master at").

Tiers and thresholds follow the class list at marigoldfe.com/fortunes-weave/classes
(issue #47).  Keys are the game's own JID_ identifiers.  The Starting tier
(Commoner, Noble; 15) is not mapped because those classes have no confirmed
identifier in job_ids.json yet; they show "—".
"""

TIER_EXP = {"Starting": 15, "Beginner": 30, "Specialty": 60, "Advanced": 100,
            "Master": 130, "Divine": 160}

TIERS = {
    "JID_呪い師": "Beginner",
    "JID_闘士": "Beginner",
    "JID_猟兵": "Beginner",
    "JID_飛駝兵": "Beginner",
    "JID_兵士": "Beginner",
    "JID_アーチャー": "Specialty",
    "JID_重装歩兵": "Specialty",
    "JID_騎甲駝兵": "Specialty",
    "JID_ブリガンド": "Specialty",
    "JID_戦車兵": "Specialty",
    "JID_軽騎兵": "Specialty",
    "JID_剣士": "Specialty",
    "JID_プリースト": "Specialty",
    "JID_セスタス": "Specialty",
    "JID_ローグ": "Specialty",
    "JID_シャーマン": "Specialty",
    "JID_天翼兵": "Specialty",
    "JID_バーディンガー": "Advanced",
    "JID_ビショップ": "Advanced",
    "JID_鍛冶師": "Advanced",
    "JID_カラドリオス": "Advanced",
    "JID_カタフラクト": "Advanced",
    "JID_踊り子": "Advanced",
    "JID_ドラグーン": "Advanced",
    "JID_ヘヴィアーマー": "Advanced",
    "JID_戦象兵": "Advanced",
    "JID_フォレストナイト": "Advanced",
    "JID_ガーディアン": "Advanced",
    "JID_ウァテス": "Advanced",
    "JID_レンジャー": "Advanced",
    "JID_シドー": "Advanced",
    "JID_スナイパー": "Advanced",
    "JID_トルバドール": "Advanced",
    "JID_ウォーリアー": "Advanced",
    "JID_バトルマスター": "Master",
    "JID_ドラゴンマスター": "Master",
    "JID_マスターアーチ": "Master",
    "JID_ボウナイト": "Master",
    "JID_フォートレス": "Master",
    "JID_聖天翼兵": "Master",
    "JID_ドルイド": "Master",
    "JID_グレートナイト": "Master",
    "JID_ハイエピタフ": "Master",
    "JID_オリハルディア": "Master",
    "JID_ホーリーランサー": "Master",
    "JID_シャドーシーカー": "Master",
    "JID_ソードマスター": "Master",
    "JID_ヴァルキュリウム": "Master",
    "JID_バトルモンク": "Master",
    "JID_ワイズマン": "Master",
    "JID_ジ・アプサラス": "Divine",
    "JID_ジ・アヴァタール": "Divine",
    "JID_ザ・ブレイド": "Divine",
    "JID_ザ・カラミティ": "Divine",
    "JID_ザ・キャバリアー": "Divine",
    "JID_ジ・エターナル": "Divine",
    "JID_ザ・ゴッドハンド": "Divine",
    "JID_ザ・トライデント": "Divine",
}


def master_at(jid: str) -> "int | None":
    """Class EXP that masters the class, or None when its tier is unknown."""
    tier = TIERS.get(jid)
    return TIER_EXP[tier] if tier else None


# Macro category of each class: the skill its Certification Exam leans on most
# (a riding, flying or armour rank of D or more where the exam needs one,
# otherwise its highest weapon or magic rank), as in the "Classes by exam
# skill" grid.  Exam ranks from marigoldfe.com/fortunes-weave/classes.
CATEGORIES = ["Sword", "Axe", "Spear", "Heavy", "Flier", "Rider", "Bow", "Gauntlet",
              "White Magic", "Black Magic"]

CATEGORY = {
    "JID_剣士": "Sword",
    "JID_シドー": "Sword",
    "JID_ソードマスター": "Sword",
    "JID_ジ・アプサラス": "Sword",
    "JID_ザ・ブレイド": "Sword",
    "JID_闘士": "Axe",
    "JID_ブリガンド": "Axe",
    "JID_ウォーリアー": "Axe",
    "JID_鍛冶師": "Axe",
    "JID_バトルマスター": "Axe",
    "JID_ジ・エターナル": "Axe",
    "JID_兵士": "Spear",
    "JID_飛駝兵": "Spear",
    "JID_重装歩兵": "Spear",
    "JID_ガーディアン": "Spear",
    "JID_ホーリーランサー": "Spear",
    "JID_ザ・トライデント": "Spear",
    "JID_ヘヴィアーマー": "Heavy",
    "JID_フォートレス": "Heavy",
    "JID_グレートナイト": "Heavy",
    "JID_天翼兵": "Flier",
    "JID_ドラグーン": "Flier",
    "JID_ドラゴンマスター": "Flier",
    "JID_聖天翼兵": "Flier",
    "JID_騎甲駝兵": "Rider",
    "JID_軽騎兵": "Rider",
    "JID_戦車兵": "Rider",
    "JID_バーディンガー": "Rider",
    "JID_カラドリオス": "Rider",
    "JID_カタフラクト": "Rider",
    "JID_戦象兵": "Rider",
    "JID_フォレストナイト": "Rider",
    "JID_トルバドール": "Rider",
    "JID_ボウナイト": "Rider",
    "JID_ハイエピタフ": "Rider",
    "JID_オリハルディア": "Rider",
    "JID_ヴァルキュリウム": "Rider",
    "JID_ザ・キャバリアー": "Rider",
    "JID_猟兵": "Bow",
    "JID_アーチャー": "Bow",
    "JID_ローグ": "Bow",
    "JID_踊り子": "Bow",
    "JID_レンジャー": "Bow",
    "JID_スナイパー": "Bow",
    "JID_マスターアーチ": "Bow",
    "JID_シャドーシーカー": "Bow",
    "JID_ザ・カラミティ": "Bow",
    "JID_セスタス": "Gauntlet",
    "JID_バトルモンク": "Gauntlet",
    "JID_ザ・ゴッドハンド": "Gauntlet",
    "JID_プリースト": "White Magic",
    "JID_ビショップ": "White Magic",
    "JID_ワイズマン": "White Magic",
    "JID_呪い師": "Black Magic",
    "JID_シャーマン": "Black Magic",
    "JID_ウァテス": "Black Magic",
    "JID_ドルイド": "Black Magic",
    "JID_ジ・アヴァタール": "Black Magic",
}


def category(jid: str) -> "str | None":
    """Macro category of a class; dismounted variants share their class's."""
    return CATEGORY.get(jid.removesuffix("下馬"))
