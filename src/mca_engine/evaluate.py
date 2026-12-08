"""Mode 1 core: cost + rule compliance of ONE manual line.

Steps: profile -> grade line (DP) -> structures per sample -> curves -> crossings -> cost.
All costs in INR Crore.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
import numpy as np
from shapely.geometry import LineString

from ingest.readers.geojson import project
from .cost_surface.earthwork import unit_costs, classify
from .cost_surface.gradeline import fit_gradeline
from .features import Feature, find_crossings
from .raster.profile import sample_profile
from .rules.curves import r_min
from .rules.geometry import fit_curves
from .rules.vertical import (route_group, max_grade_profile, grade_sections, vertical_curves,
                             lwr_checks, station_checks)

NOT_INCLUDED = ("land acquisition (the R&R figure covers houses only)", "forest compensation", "stations/yards", "OHE/S&T",
                "culverts", "retaining walls", "mega/important bridges (extra)", "LT lines")


@dataclass
class LineResult:
    line_id: str
    length_m: float
    cost: dict
    total_cr: float
    violations: list
    warnings: list
    curves: list
    structures: list        # [{'type','from','to','length_m'}]
    crossings: list         # [{'kind','chainage','cost_cr','note'}]
    profile: dict           # ch, ground, formation, unit cost per km (arrays for plotting / hotspots)
    not_included: tuple = NOT_INCLUDED
    vertical: dict = field(default_factory=dict)
    cautions: list = field(default_factory=list)   # [{'layer_key','name','from','to'}] - reported, not violations
    houses: int = 0                                 # buildings inside the corridor the line will need (to be removed)
    urban_m: float = 0.0                            # metres of the line through a town or city
    structure_spans: list = field(default_factory=list)   # [(from, to)] chainage of every structure that must sit on a straight (with its margin applied by the rule)

    @property
    def compliant(self) -> bool:
        return not self.violations

    def summary(self) -> str:
        c = ", ".join(f"{k} {v:,.1f}" for k, v in self.cost.items() if v)
        return (f"{self.line_id}: {self.total_cr:,.1f} Cr over {self.length_m/1000:.2f} km "
                f"[{c}] violations={len(self.violations)}")


def _intervals(types: np.ndarray, ch: np.ndarray, ds: float, wanted: str):
    out, i, n = [], 0, len(types)
    while i < n:
        if types[i] == wanted:
            j = i
            while j + 1 < n and types[j + 1] == wanted:
                j += 1
            a, b = max(0.0, ch[i] - ds / 2), min(ch[-1], ch[j] + ds / 2)
            out.append({"type": wanted, "from": float(a), "to": float(b), "length_m": float(b - a)})
            i = j + 1
        else:
            i += 1
    return out


def _inside(ch: float, ivs: list) -> bool:
    return any(iv["from"] <= ch <= iv["to"] for iv in ivs)


def evaluate_line(line_id: str, line: LineString, dem, features: list[Feature], p, r, water=None, buildings=None) -> LineResult:
    viol, warns = [], []
    prof = sample_profile(line, dem, p.sample_spacing_m)
    for a, b in prof.gaps:
        viol.append({"kind": "dem_gap", "from": a, "to": b, "detail": "no DEM data (interpolated)"})

    # --- horizontal first: fitted radii limit the gradient on curves (IRPWM Para 416)
    coords = np.asarray(line.coords)[:, :2]
    curves = fit_curves(coords, p)
    max_grade = max_grade_profile(prof.ch, curves, p.ruling_gradient, p.grade_comp_round_n)

    # --- vertical: grade line + earthwork / structures per sample
    form, nodes = fit_gradeline(prof.ground, prof.ds, p, r, max_grade)
    sections = grade_sections(prof.ch, form, nodes)
    h = form - prof.ground
    uc = unit_costs(h, p, r)
    w = np.full(len(h), prof.ds / 1000.0)
    w[0] = w[-1] = prof.ds / 2000.0
    cost = {k: float(np.sum(v * w)) for k, v in uc.items()}
    length_km = line.length / 1000.0
    if p.steep_pway_penalty:       # V6 (scope expansion, off by default): P.Way life halves above 1 in 100
        pw = sum((sc["b"] - sc["a"]) / 1000.0 * (p.steep_pway_multiplier if abs(sc["g"]) > 0.01 else 1.0)
                 for sc in sections)
    else:
        pw = length_km
    cost["permanent_way"] = pw * r.pway_per_km * p.track_factor
    types = classify(h, p)
    structs = _intervals(types, prof.ch, prof.ds, "tunnel") + _intervals(types, prof.ch, prof.ds, "viaduct")
    covered = structs                      # crossings inside these are not charged separately

    # --- crossings
    crossings, nogo, cautions, cw = find_crossings(line, features, p.crossing_merge_m)
    warns += cw
    for z in nogo:
        viol.append({"kind": "nogo", "from": z["from"], "to": z["to"], "detail": z["name"]})
    cost.update(major_bridge=0.0, minor_bridge=0.0, rob=0.0, rub=0.0, ht_crossings=0.0)
    major_spans, crossing_rows, bridge_spans = [], [], []     # bridge_spans: (from, to, label) of every bridge / ROB, for the straight-track rule
    # water spans MEASURED along the alignment (width = length of line inside the water extent), if a mask is given
    runs = water.runs_along(line, dem.crs, p.water_step_m) if water is not None else []
    used_runs: dict[int, str] = {}                              # water run -> 'major' (a major river crosses it) or 'minor'
    lake_runs = water.lake_mask(p.lake_min_width_m, p.lake_compactness_min).runs_along(line, dem.crs, p.water_step_m) if water is not None else []

    def water_run(ch):
        for i, (a, b) in enumerate(runs):
            if a - p.water_tol_m <= ch <= b + p.water_tol_m:
                return i, b - a
        return None

    for c in crossings:
        hh = float(np.interp(c.chainage, prof.ch, h))
        sin_t = max(math.sin(math.radians(c.angle_deg)), 0.1)
        in_tunnel = _inside(c.chainage, [s for s in covered if s["type"] == "tunnel"])
        in_cover = _inside(c.chainage, covered)
        amt, note, wt = 0.0, "", None
        meas = water_run(c.chainage) if c.kind in ("river_major", "stream_minor") else None
        if meas is not None:
            seen = meas[0] in used_runs
            if c.kind == "river_major":
                used_runs[meas[0]] = "major"
            else:
                used_runs.setdefault(meas[0], "minor")
            if seen:                                               # the same water crossed by another mapped reach
                crossing_rows.append({"kind": c.kind, "chainage": c.chainage, "cost_cr": 0.0, "note": "same water crossing", "angle_deg": round(float(c.angle_deg), 1)})
                continue
        if c.kind == "river_major":
            span = meas[1] if meas else float(c.attrs.get("width_m", 0)) / sin_t
            skew = 90.0 - c.angle_deg
            if skew > p.max_skew_deg and not in_tunnel:
                viol.append({"kind": "skew", "from": c.chainage, "to": c.chainage,
                             "detail": f"river crossing skew {skew:.0f} deg > {p.max_skew_deg:g}"})
            if "width_m" not in c.attrs:
                warns.append(f"river at ch {c.chainage:.0f} has no width_m; span taken as 0")
            if not in_cover:
                amt = span * r.major_bridge_per_m * p.track_factor
                cost["major_bridge"] += amt
                major_spans.append((c.chainage - span / 2, c.chainage + span / 2))
                bridge_spans.append((c.chainage - span / 2, c.chainage + span / 2, f"bridge over a major river ({span:.0f} m)"))
                note = f"span {span:.0f} m " + ("measured" if meas else "assumed")
        elif c.kind == "stream_minor":
            span = meas[1] if meas else float(c.attrs.get("width_m", p.minor_default_span_m)) / sin_t
            if not in_cover:
                amt = span * r.minor_bridge_per_m * p.track_factor
                cost["minor_bridge"] += amt
                bridge_spans.append((c.chainage - span / 2, c.chainage + span / 2, f"minor bridge ({span:.0f} m)"))
                note = f"span {span:.0f} m " + ("measured" if meas else "assumed")
        elif c.kind.startswith("road"):
            if not in_cover:
                tag = f" {c.attrs.get('group', '')} {float(c.attrs['width_m']):g} m" if c.attrs.get("width_m") else ""
                if hh >= p.rub_min_fill_m:
                    amt, note = r.rub_each, "RUB" + tag
                    cost["rub"] += amt
                else:
                    amt, note = r.rob_each, "ROB" + tag
                    cost["rob"] += amt
                    bridge_spans.append((c.chainage - p.rob_structure_m / 2, c.chainage + p.rob_structure_m / 2, "road bridge (ROB)"))
        elif c.kind == "ht":
            if c.attrs.get("kv") is None:
                kv = int(p.ht_unknown_kv)
                warns.append(f"HT line at ch {c.chainage:.0f} has no voltage; {kv} kV assumed")
            else:
                kv = int(c.attrs["kv"])
            if kv not in r.ht_crossing_each:
                raise ValueError(f"no HT crossing rate for {kv} kV")
            lo, hi = min(r.ht_crossing_each), max(r.ht_crossing_each)
            wt = (kv - lo) / (hi - lo)                              # min-max voltage weight, 0..1 (reporting only)
            if not in_cover:
                amt, note = r.ht_crossing_each[kv], f"{kv} kV"
                cost["ht_crossings"] += amt
        else:
            warns.append(f"unknown feature kind '{c.kind}' ignored")
            continue
        crossing_rows.append({"kind": c.kind, "chainage": c.chainage, "cost_cr": amt, "note": note, "weight": wt, "angle_deg": round(float(c.angle_deg), 1)})
    # water crossed with no mapped stream line (lake, pond, wide floodplain): charged as a major bridge
    for i, (a, b) in enumerate(runs):
        if i in used_runs or b - a < p.water_body_min_m or _inside((a + b) / 2, covered):
            continue
        amt = (b - a) * r.major_bridge_per_m * p.track_factor
        cost["major_bridge"] += amt
        major_spans.append((a, b))
        bridge_spans.append((a, b, f"bridge over water ({b - a:.0f} m)"))
        crossing_rows.append({"kind": "water_body", "chainage": (a + b) / 2, "cost_cr": amt,
                              "note": f"span {b - a:.0f} m measured, no mapped stream"})
        warns.append(f"water body crossed at ch {a:.0f}-{b:.0f} (no mapped stream); charged as major bridge")
    # --- water rules. Lakes and reservoirs are always gone around. A long bridge is only for a MAJOR river.
    tunnels = [x for x in covered if x["type"] == "tunnel"]
    for a, b in lake_runs:
        if b - a > p.lake_cross_tolerance_m and not _inside((a + b) / 2, tunnels):
            viol.append({"kind": "lake_crossing", "from": a, "to": b,
                         "detail": f"crosses {(b - a) / 1000:.1f} km of lake / reservoir: it must be gone around, not bridged"})
    for i, (a, b) in enumerate(runs):
        if _inside((a + b) / 2, tunnels) or any(la < b and lb > a and min(b, lb) - max(a, la) > p.lake_cross_tolerance_m for la, lb in lake_runs):
            continue                                               # in a tunnel, or already reported as a lake crossing
        kind = used_runs.get(i)
        if kind is None:                                           # water with no mapped river through it: a pond or lake
            if b - a >= p.water_body_min_m:
                viol.append({"kind": "lake_crossing", "from": a, "to": b,
                             "detail": f"crosses {b - a:.0f} m of water with no river through it (pond or lake): it must be gone around"})
            continue
        limit = p.bridge_max_major_m if kind == "major" else p.bridge_max_minor_m
        if b - a > limit:
            viol.append({"kind": "bridge_length", "from": a, "to": b,
                         "detail": f"a bridge of {b - a:,.0f} m over a {'major river' if kind == 'major' else 'minor river or stream'}; the longest allowed is {limit:,.0f} m"
                                   + ("" if kind == "major" else " (only a major river may need a longer bridge)")})

    # --- structures are built on a straight: every bridge, viaduct and tunnel, and structure_straight_extra_m of track before and after it,
    # must be clear of every curve (tangent point to tangent point, i.e. including the transitions). Short structures (box culverts, RUBs) are exempt.
    # (This replaces the older check that only covered tunnels and major bridges, with no margin: extra = 0 gives that behaviour back, plus viaducts.)
    extra = float(p.structure_straight_extra_m)
    straight_spans = []
    if extra >= 0:
        ivs = ([(x["from"], x["to"], f"{x['type']} ({x['length_m']:.0f} m)") for x in structs]
               + [(a_, b_, lab) for a_, b_, lab in bridge_spans])
        ivs = [(a_, b_, lab) for a_, b_, lab in ivs if b_ - a_ >= p.structure_straight_min_len_m]
        straight_spans = [(float(a_), float(b_)) for a_, b_, _ in ivs]
        for cf in curves:
            if cf.span is None:
                continue
            ts, st = cf.span
            for a_, b_, lab in ivs:
                if ts < b_ + extra and st > a_ - extra:
                    viol.append({"kind": "curve_on_structure", "from": max(ts, a_ - extra), "to": min(st, b_ + extra),
                                 "detail": f"the curve at ch {cf.chainage_ip:,.0f} (R {cf.R:,.0f} m, ch {ts:,.0f}-{st:,.0f}) reaches the {lab} at ch {a_:,.0f}-{b_:,.0f}: "
                                           f"a structure and {extra:g} m of track either side must be straight"})
                    break                                           # one report per curve is enough

    # --- the longest single viaduct / tunnel allowed (limits set in the Limits card)
    for s_ in structs:
        lim = p.viaduct_max_m if s_["type"] == "viaduct" else p.tunnel_max_m
        if lim and s_["length_m"] > lim:
            viol.append({"kind": f"{s_['type']}_length", "from": s_["from"], "to": s_["to"],
                         "detail": f"a {s_['type']} of {s_['length_m']:,.0f} m; the longest allowed is {lim:,.0f} m"})

    # --- viaducts are for rivers (and tunnels for ridges); a viaduct over a valley or dip is not offered
    for s_ in structs:
        if s_["type"] != "viaduct" or s_["length_m"] < p.viaduct_min_check_m:
            continue
        a_, b_, tol = s_["from"], s_["to"], p.viaduct_river_tolerance_m
        near_river = (any(c.kind in ("river_major", "stream_minor") and a_ - tol <= c.chainage <= b_ + tol for c in crossings)
                      or any(la < b_ + tol and lb > a_ - tol for la, lb in runs))
        if not near_river:
            viol.append({"kind": "viaduct_not_over_river", "from": a_, "to": b_,
                         "detail": f"a viaduct of {s_['length_m']:,.0f} m where there is no river (a valley or dip): viaducts are only for rivers; "
                                   "fill it as an embankment or move the line"})

    # --- horizontal: curve rule results
    for cf in curves:
        if not cf.ok:
            a_, b_ = cf.span or (cf.chainage_ip, cf.chainage_ip)
            what = f"curve at chainage {cf.chainage_ip / 1000:.2f} km" if cf.transition is None else f"IP {cf.vertex}: deflection {cf.deflection_deg:.1f} deg"
            viol.append({"kind": "radius", "from": a_, "to": b_, "detail": f"{what}, {cf.reason}"})
            continue
        # (curves on structures are checked above, by the structure-straight rule, together with the track before and after each structure)

    # --- vertical rules (V1 enforced inside the DP; assert the invariant)
    g = np.abs(np.diff(form)) / prof.ds
    assert np.all(g <= max_grade + 1e-9), "grade line violates (compensated) ruling gradient"
    group = route_group(p.design_speed_kmph, p.route_group)
    vcs, vv = vertical_curves(sections, group)                       # V2
    lv, lw = lwr_checks(sections, curves, p.temp_zone)               # V3, V4
    viol += vv + lv
    warns += lw
    stations = []
    for f in features:
        if f.kind == "station":
            if line.distance(f.geom) > p.station_snap_m:
                warns.append("a station point is farther than station_snap_m from the line - ignored")
            else:
                stations.append(line.project(f.geom))
    viol += station_checks(sections, curves, stations, p)             # V5

    # --- houses in the corridor the line will need (R&R) and towns / cities passed through
    houses, urban_m = 0, 0.0
    if buildings is not None:
        lw = project(line, dem.crs, "EPSG:4326")
        houses = buildings.strip_count(lw, p.corridor_width_m / 2.0)
        cost["rr"] = houses * p.r_and_r_per_house_cr
        for a_, b_ in buildings.urban_runs_along(lw, p, line.length):
            cautions.append({"layer_key": "urban_area", "name": "town or city", "from": a_, "to": b_, "priority": 1})
            urban_m += b_ - a_

    total = float(sum(cost.values()))
    return LineResult(
        line_id, float(line.length), cost, total, viol, warns, curves, structs, crossing_rows,
        {"chainage": prof.ch, "ground": prof.ground, "formation": form,
         "unit_cost_cr_per_km": sum(uc.values())},
        cautions=cautions, houses=houses, urban_m=urban_m, structure_spans=straight_spans,
        vertical={"route_group": group, "sections": sections, "vertical_curves": vcs, "stations": stations,
                  "max_grade": max_grade})
