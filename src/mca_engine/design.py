"""The designed alignment for display: where the curves are.

IP polyline (hand drawn, generated): the smooth path with the fitted transition-arc-transition curves.
Dense polyline (digitised): the line itself (its curves are already in it) with the measured curve stretches marked.
Each curve has a radius, a deflection, a length and whether it meets R_min for the design speed.
"""
from __future__ import annotations
import numpy as np
from shapely.geometry import LineString, mapping
from shapely.ops import substring

from ingest.readers.dem_fetch import utm_epsg
from ingest.readers.geojson import project
from mca_engine.rules.curves import r_min
from mca_engine.rules.geometry import design_path, fit_curves, is_dense

MAX_CURVE_GEOMS = 400


def _wgs(line_m: LineString, crs: str, tol: float = 0.0):
    g = line_m.simplify(tol) if tol else line_m
    return mapping(project(g, crs, "EPSG:4326"))


def design_alignment(line_wgs: LineString, params) -> dict:
    crs = utm_epsg(line_wgs.centroid.x, line_wgs.centroid.y)
    lm = project(line_wgs, "EPSG:4326", crs)
    co = np.asarray(lm.coords)[:, :2]
    fits = fit_curves(co, params)
    dense = is_dense(co, params)
    rmin = r_min(params.design_speed_kmph)
    curves = []
    if dense:
        geometry = _wgs(lm, crs, 2.0)
        for n, f in enumerate(fits):
            a, b = f.span
            g = substring(lm, max(0.0, a), min(lm.length, b)) if n < MAX_CURVE_GEOMS else None
            curves.append({"n": n, "chainage": f.chainage_ip, "R": f.R, "deflection": f.deflection_deg, "length_m": f.curve_length,
                           "ok": f.ok, "reason": f.reason, "transition": None,
                           "geometry": _wgs(g, crs, 2.0) if g is not None and g.length > 0 else None})
        mode = "measured"
    else:
        path, pieces = design_path(co, fits)
        geometry = _wgs(LineString(path), crs)
        for n, f in enumerate(fits):
            pts = pieces.get(f.vertex)
            curves.append({"n": n, "chainage": f.chainage_ip, "R": f.R, "deflection": f.deflection_deg, "length_m": f.curve_length,
                           "ok": f.ok, "reason": f.reason, "transition": f.transition,
                           "geometry": _wgs(LineString(pts), crs) if pts is not None and len(pts) > 1 else None})
        mode = "fitted"
    return {"mode": mode, "r_min": rmin, "length_m": lm.length, "geometry": geometry, "curves": curves,
            "n_below_rmin": sum(not c["ok"] for c in curves)}
