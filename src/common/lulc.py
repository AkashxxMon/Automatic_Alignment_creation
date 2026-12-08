"""Decode Bhuvan SISDP Phase 2 (10k, 2016-2019) LULC codes (field REG_DESCRI). No database change needed.

Code layout (8 characters), e.g. ALCLCL01 / BUURCU03:
    chars 1-2  L1 group        AL, BU, FR, OT, WB, WL, GG
    chars 3-4  L2 code         for BU it is the built-up type (IA, RU, TR, UR); for the others kept as the raw code
    chars 5-6  L3 code         kept as the raw code
    chars 7-8  class number    01, 02 ... (int)

Group names are a best-guess reading of the prefixes (docs/lulc_classes.md), NOT stored in the data:
check them against the SIS-DP legend. Codes that are not in the legend still decode by prefix, with in_legend=False.
"""
from __future__ import annotations

from dataclasses import dataclass

L1_GROUP = {
    "AL": "Agricultural land",
    "BU": "Built-up",
    "FR": "Forest",
    "OT": "Others",
    "WB": "Water bodies",
    "WL": "Wastelands",
    "GG": "Unknown (GG)",
}

BU_TYPE = {            # chars 3-4 when L1 is BU
    "IA": "Industrial",
    "RU": "Rural",
    "TR": "Transport",
    "UR": "Urban",
}

# Codes listed in the legend (lulc_classes.md). Anything else decodes by prefix but is flagged in_legend=False.
LEGEND_CODES = frozenset("""
ALACAC01 ALAPAP01 ALAPAP02 ALCLCL00 ALCLCL01 ALCLCL02 ALFLFL01
BUIAIA01 BUIAIA02 BUIAIA03 BUIAIA04 BUIAIA05 BUIAIA06
BURUHD01 BURUMV01 BURUOR01 BURUOR02 BURUOR03 BURUOR04 BURUVS01
BUTRTI01 BUTRTI02 BUTRTI03 BUTRTI04 BUTRTI05 BUTRTN00 BUTRTN01 BUTRTN02 BUTRTN03
BUURCU00 BUURCU01 BUURCU02 BUURCU03 BUURCU04 BUUROU01 BUUROU02 BUUROU03 BUUROU04 BUURPU01
FRFPFP01 FRFRCF01 FRFRCF02 FRFRCF03 FRFROF01 FRFROF02 FRFROF03 FRSMSM01
OTMQMQ01 OTMQMQ02 OTMQMQ03 OTSPSP01
WBCDCD01 WBCDCD02 WBCDCD03 WBCDCD04 WBLPLP01 WBLPLP03 WBRSRI01 WBRSST01 WBRSST02 WBRTRT01
WLBLBR01 WLBLSW01 WLGRGL01 WLGRRL01 WLSASA01 WLSASC01 WLSASD01 WLSASR01 WLSLDS01 WLSLSS01 WLWLWL01 WLWLWL02
GGGGGG03
""".split())


@dataclass(frozen=True)
class LulcClass:
    code: str
    l1_code: str
    l1_group: str
    l2_code: str
    l2_group: str | None     # only for BU
    l3_code: str
    seq: int | None
    in_legend: bool


def decode(code: str | None) -> LulcClass | None:
    """REG_DESCRI value -> LulcClass (None for a missing / malformed code)."""
    if not code or len(code) != 8:
        return None
    code = code.strip().upper()
    l1, l2, l3, n = code[:2], code[2:4], code[4:6], code[6:]
    return LulcClass(
        code=code, l1_code=l1, l1_group=L1_GROUP.get(l1, f"Unknown ({l1})"),
        l2_code=l2, l2_group=BU_TYPE.get(l2) if l1 == "BU" else None,
        l3_code=l3, seq=int(n) if n.isdigit() else None, in_legend=code in LEGEND_CODES)


def sql_case(column: str = "reg_descri", part: str = "l1_group") -> str:
    """SQL CASE expression that decodes the code inside a query, so the table itself stays unchanged.
    part: 'l1_code' | 'l1_group' | 'l2_group' (BU type, NULL for other groups).
    Example:  SELECT {sql_case()} AS lulc_group, geom FROM osm_india.bhuvan_sisdp_phase2_lulc_10k_2016_2019"""
    if part == "l1_code":
        return f"left({column}, 2)"
    if part == "l1_group":
        whens = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in L1_GROUP.items())
        return f"CASE left({column}, 2) {whens} END"
    if part == "l2_group":
        whens = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in BU_TYPE.items())
        return f"CASE WHEN left({column}, 2) = 'BU' THEN CASE substr({column}, 3, 2) {whens} END END"
    raise ValueError(f"unknown part: {part}")
