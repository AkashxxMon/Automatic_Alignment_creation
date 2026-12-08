"""Vertical-alignment rules from IRPWM 2020 (ACS to 26-09-2024). Paragraph refs in each function.

IRPWM gives NO ruling gradient, grade length, yard gradient or HFL freeboard: those are inputs.
"""
from __future__ import annotations
import math
import numpy as np

GROUP_RV = {"A": 4000.0, "B": 3000.0, "C": 2500.0, "D": 2500.0, "E": 2500.0}   # Para 417
VC_THRESHOLD = 0.004          # vertical curve needed if |g1-g2| >= 4 mm/m (Para 417)
LWR_PCE_GRADE = 1 / 100       # Para 326(3): steeper needs PCE approval + heavier track
CATCH_SIDING_GRADE = 1 / 80   # definition p.26: falling towards station
SLIP_SIDING_GRADE = 1 / 100   # definition p.29: falling away from station


def route_group(design_speed_kmph: float, override: str | None = None) -> str:
    """Para 201: A<=160, B<=130, D<=110 km/h. (Group C = suburban, never derived.)"""
    if override:
        return override.upper()
    return "D" if design_speed_kmph <= 110 else "B" if design_speed_kmph <= 130 else "A"


def compensation(R: float) -> float:
    """Para 416: compensation for curvature = 70/R percent (as a decimal gradient: 0.7/R)."""
    return 0.7 / R


def compensated_gradient(R: float, ruling_gradient: float, round_n: int = 5) -> float:
    """Gradient allowed on a curve of radius R: ruling gradient minus the compensation, then stated as '1 in N' with N ROUNDED UP to a
    multiple of round_n (a flatter gradient), exactly as in the project's Grade Compensation Sheet: R 500 m, RG 1 in 200 ->
    0.5 - 0.14 = 0.36 % = 1 in 277.8 -> 1 in 280. round_n = 0 keeps the unrounded value."""
    g = ruling_gradient - compensation(R)
    if g <= 0:
        return 0.0
    if round_n and round_n > 0:
        n = math.ceil(1.0 / g / round_n - 1e-9) * round_n
        return 1.0 / n
    return g


def degree_of_curve(R: float) -> float:
    return 1750.0 / R           # the manual's own example: 583 m = 3 deg


def max_grade_profile(ch: np.ndarray, curves, ruling_gradient: float, round_n: int = 5) -> np.ndarray:
    """Allowed gradient on each sample interval: RG, minus 70/R on fitted curves (V1).
    A curve occupies ch_ip +/- curve_length/2 (transition + arc + transition)."""
    mid = (ch[:-1] + ch[1:]) / 2.0
    g = np.full(len(mid), float(ruling_gradient))
    for c in curves:
        if c.R is None:
            continue
        on = (mid >= c.chainage_ip - c.curve_length / 2) & (mid <= c.chainage_ip + c.curve_length / 2)
        g[on] = np.minimum(g[on], compensated_gradient(c.R, ruling_gradient, round_n))
    return g


def grade_sections(ch, formation, nodes):
    return [{"a": float(ch[a]), "b": float(ch[b]),
             "g": float((formation[b] - formation[a]) / (ch[b] - ch[a]))}
            for a, b in zip(nodes[:-1], nodes[1:])]


def vertical_curves(sections, group: str):
    """V2 (Para 417): where grades differ by >= 0.4%, L ~ Rv*dg, T ~ L/2 must fit inside both adjoining sections."""
    Rv = GROUP_RV[group]
    out, viol = [], []
    for s0, s1 in zip(sections[:-1], sections[1:]):
        dg = abs(s1["g"] - s0["g"])
        if dg < VC_THRESHOLD:
            continue
        L = Rv * dg
        fits = L <= min(s0["b"] - s0["a"], s1["b"] - s1["a"])
        out.append({"chainage": s0["b"], "dg": dg, "Rv": Rv, "length_m": L,
                    "offset_m": L * L / (8 * Rv), "fits": fits})
        if not fits:
            viol.append({"kind": "vertical_curve", "from": s0["b"] - L / 2, "to": s0["b"] + L / 2,
                         "detail": f"vertical curve {L:.0f} m does not fit between grade breaks"})
    return out, viol


def lwr_checks(sections, curves, zone: int):
    """V3 + V4 (Para 326, Annex 3/19). Returns (violations, warnings)."""
    steepest = 1 / 80 if zone == 4 else 1 / 65
    combo_deg = 4.0 if zone == 4 else 5.0
    viol, warn = [], []
    for s in sections:
        ag = abs(s["g"])
        if ag <= LWR_PCE_GRADE + 1e-12:
            continue
        if ag > steepest + 1e-12:
            viol.append({"kind": "lwr_grade", "from": s["a"], "to": s["b"],
                         "detail": f"grade 1 in {1/ag:.0f} steeper than LWR limit 1 in {1/steepest:.0f}"})
            continue
        warn.append(f"ch {s['a']:.0f}-{s['b']:.0f}: grade 1 in {1/ag:.0f} steeper than 1 in 100 - "
                    "needs PCE approval + heavier track (Para 326(3))")
        for c in curves:
            if c.R is None or c.chainage_ip + c.curve_length / 2 < s["a"] or c.chainage_ip - c.curve_length / 2 > s["b"]:
                continue
            if degree_of_curve(c.R) > combo_deg:
                viol.append({"kind": "curve_grade_combo", "from": s["a"], "to": s["b"],
                             "detail": f"{degree_of_curve(c.R):.1f} deg curve on grade steeper than 1 in 100 (limit {combo_deg:g} deg)"})
    return viol, warn


def station_checks(sections, curves, stations, p):
    """V5 + station-on-straight (+ optional yard gradient). stations = chainages (m)."""
    viol = []
    W, Y = p.station_approach_m, p.station_yard_length_m
    for S in stations:
        for s in sections:
            ag = abs(s["g"])
            if s["b"] > S - W and s["a"] < S:                       # approach before the station
                if s["g"] < -CATCH_SIDING_GRADE:
                    viol.append(_st(S, f"falling towards station at 1 in {1/ag:.0f} (> 1 in 80): catch siding needed"))
                if s["g"] > SLIP_SIDING_GRADE:
                    viol.append(_st(S, f"falling away from station at 1 in {1/ag:.0f} (> 1 in 100): slip siding needed"))
            if s["a"] < S + W and s["b"] > S:                       # approach after the station
                if s["g"] > CATCH_SIDING_GRADE:
                    viol.append(_st(S, f"falling towards station at 1 in {1/ag:.0f} (> 1 in 80): catch siding needed"))
                if s["g"] < -SLIP_SIDING_GRADE:
                    viol.append(_st(S, f"falling away from station at 1 in {1/ag:.0f} (> 1 in 100): slip siding needed"))
            if p.station_yard_gradient is not None and s["b"] > S - Y / 2 and s["a"] < S + Y / 2 and ag > p.station_yard_gradient:
                viol.append(_st(S, f"yard grade 1 in {1/ag:.0f} steeper than yard limit"))
        for c in curves:
            if c.R is not None and abs(c.chainage_ip - S) < c.curve_length / 2 + Y / 2:
                viol.append(_st(S, f"station yard overlaps curve at IP {c.vertex} (stations must be on straight)"))
    return viol


def _st(S, detail):
    return {"kind": "station", "from": S, "to": S, "detail": detail}
