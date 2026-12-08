"""Curve feasibility rules, transcribed from the 'Curve Calculation Design' sheet
(IRPWM-2020, CS No.10; BG G=1750 mm; Ca max 185, Cd max 100, booked goods speed 65).

Differences from the sheet (deliberate):
  * Ca is NOT left uncapped: a radius needing Ca > 185 is infeasible at that speed.
  * Speed is checked against the max permissible speed for that radius.
"""
from __future__ import annotations
import math
from dataclasses import dataclass
from functools import lru_cache

CA_MAX = 185.0
CD_MAX = 100.0
BOOKED_GOODS_KMPH = 65.0
RATE_LIMIT_MM_S = 50.0       # restricted transition (CTE approval) not used
CANT_EXCESS_LIMIT = 75.0

# Candidate radii (m) the fitter may choose from; R_min of the design speed is added.
STANDARD_RADII = (20000, 15000, 12000, 10000, 8000, 6000, 5000, 4000, 3500, 3000,
                  2500, 2000, 1750, 1500, 1250, 1000, 900, 800, 700, 650, 600,
                  550, 500, 450, 400, 350, 300)


def _ceil_to(x: float, m: float) -> float:
    return math.ceil(x / m - 1e-9) * m


def max_permissible_speed(R: float) -> float:
    return 5.0 * math.floor(0.27 * math.sqrt(R * (CA_MAX + CD_MAX)) / 5.0)


def equilibrium_cant(V: float, R: float) -> float:
    return 13.78 * V * V / R


@dataclass(frozen=True)
class CurveSpec:
    R: float
    V: float
    ca: float
    cd: float
    transition: float        # m
    v_max: float
    ok: bool
    reasons: tuple


def curve_spec(R: float, V: float) -> CurveSpec:
    ceq = equilibrium_cant(V, R)
    cd = ceq / 2.0 if ceq < 200.0 else CD_MAX
    ca = max(0.0, _ceil_to(ceq - cd, 5.0))
    ca_t = min(ca, CA_MAX)
    L = max(0.0056 * ca_t * V, 0.0056 * cd * V, 0.72 * ca_t)
    L = max(20.0, _ceil_to(L, 10.0))
    rate = ca * V / (L * 3.6)
    vmax = max_permissible_speed(R)
    bad = []
    if V > vmax:
        bad.append(f"speed {V:g} > max permissible {vmax:g} at R={R:g}")
    if ca > CA_MAX:
        bad.append(f"cant {ca:g} > {CA_MAX:g}")
    if cd > CD_MAX:
        bad.append(f"cant deficiency {cd:g} > {CD_MAX:g}")
    if rate > RATE_LIMIT_MM_S:
        bad.append(f"rate of change {rate:.1f} > {RATE_LIMIT_MM_S:g} mm/s")
    if ca - equilibrium_cant(BOOKED_GOODS_KMPH, R) > CANT_EXCESS_LIMIT:
        bad.append("cant excess at booked goods speed > 75 mm")
    return CurveSpec(R, V, ca, cd, L, vmax, not bad, tuple(bad))


@lru_cache(maxsize=None)
def r_min(V: float) -> float:
    """Smallest radius (5 m steps) for which curve_spec is OK at speed V."""
    R = 100.0
    while R < 50000.0:
        if curve_spec(R, V).ok:
            return R
        R += 5.0
    raise ValueError(f"no feasible radius found for V={V}")


def candidate_radii(V: float) -> list[float]:
    rm = r_min(V)
    c = sorted({float(r) for r in STANDARD_RADII if r >= rm} | {rm}, reverse=True)
    return c
