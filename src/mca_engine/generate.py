"""Generate candidate alignments between two points (Mode 2 prototype): least-cost path over a corridor raster.

Cost surface (Cr per cell length), a PROXY for the real scorer:
  base (earth + drains + permanent way)  x  terrain multiplier from ground slope
  + water crossed (bridge cost per metre)  + roads (ROB/RUB) + HT lines + streams (bridge cost)
  x soft penalty on 'caution' areas;  no-go areas are impassable.
The raster path is simplified until every curve fits (radius >= R_min with its tangent room), then scored by the exact
engine like any drawn line. Direction-dependent rules (ruling gradient along the line, curve compensation) cannot be
expressed in an isotropic cost raster, so they are checked only when the result is scored.
"""
from __future__ import annotations
import math
import os
import time
from pathlib import Path

import numpy as np
import shapely
from affine import Affine
from pyproj import Transformer
from rasterio.features import rasterize
from scipy import ndimage
from scipy.ndimage import distance_transform_edt, gaussian_filter, gaussian_filter1d
from shapely.geometry import LineString, MultiLineString, Point
from shapely.ops import substring
from skimage.graph import MCP_Geometric

from ingest.readers.dem_fetch import utm_epsg
from ingest.readers.geojson import project
from mca_db import repository as repo
from mca_engine.raster.dem import GridDEM
from mca_engine.raster.water import WaterMask
from mca_engine.evaluate import evaluate_line
from mca_engine.rules.geometry import fit_curves, is_dense
from mca_engine.runner import Cancelled, corridor_bbox, ensure_dem

try:
    import torch
    from mca_engine.gpu import device as gdevice, field as gfield, heading as gheading, ips as gips
    HAVE_GPU = True
except ImportError:                                            # no torch: the classic (CPU) engine is used
    HAVE_GPU = False

PRESETS = [   # internal ways to explore routes only: name, terrain weight x, caution x, road/HT/stream x, water x, tunnel/viaduct x
    ("base", 1.0, 1.0, 1.0, 1.0, 1.0),
    ("avoid obstacles", 1.0, 1.0, 1.0, 3.0, 3.0),
    ("easier ground", 2.0, 1.0, 1.0, 3.0, 1.0),                  # easier ground never means water: water stays expensive here too
    ("avoid constraints", 1.0, 3.0, 2.0, 1.0, 1.0),
    ("flat lands", 3.0, 1.5, 1.0, 3.0, 10.0),                    # follows the flat ground: steep land and anything that needs a tunnel or viaduct cost a lot
]
MAX_KM = 3500.0        # only a sanity guard against a mistyped point (India is about 3,200 km long): long routes are searched in segments
MAX_CELLS = 6_000_000


def _shapes(feats, kinds, value):
    out = []
    for f in feats:
        if f.kind in kinds and not f.geom.is_empty:
            v = value(f)
            if v is not None:
                out.append((f.geom, float(v)))
    out.sort(key=lambda t: t[1])                  # larger values are burned last
    return out


def _burn(shapes, shape, tf, all_touched=False, fill=0.0):
    if not shapes:
        return np.full(shape, fill, dtype="float32")
    return rasterize(shapes, out_shape=shape, transform=tf, fill=fill, all_touched=all_touched, dtype="float32")


def _burn_nogo(shapes, shape, tf, res, min_cover=0.35):
    """No-go areas on the grid. On a fine grid a cell is no-go if the area touches it. On a coarse grid (the wide search) that would turn every
    thin strip (a road reserve, a forest edge, a town boundary) into a wall one cell thick and cut A off from B, so a cell is no-go only if the
    areas cover at least min_cover of it, measured on a grid up to 8x finer. The detailed search re-checks everything at full detail."""
    k = int(min(8, max(1, math.ceil(res / 60.0)))) if res > 40.0 else 1
    if k == 1 or not shapes:
        return _burn(shapes, shape, tf, True) > 0
    h, w = shape
    tf2 = Affine(res / k, 0, tf.c, 0, -res / k, tf.f)
    a = rasterize(shapes, out_shape=(h * k, w * k), transform=tf2, fill=0, all_touched=False, dtype="uint8")
    return a.reshape(h, k, w, k).mean(axis=(1, 3)) >= min_cover


def relief_layers(z, sigma_m, p, r, res):
    """(tunnel, viaduct) cost per cell: where the ground is above its smoothed level by more than the cut limit (a ridge a line cannot
    climb at the ruling gradient) or below it by more than the fill limit (a valley). The smoothed level is computed on a decimated grid
    (about 40 cells per sigma): a blur over kilometres does not need 10 m cells, and it is far faster."""
    k = int(max(1, math.floor(sigma_m / res / 40.0)))
    if k > 1:
        h, w = z.shape
        hh, ww = -(-h // k) * k, -(-w // k) * k
        zp = np.pad(z, ((0, hh - h), (0, ww - w)), mode="edge")
        zs = zp.reshape(hh // k, k, ww // k, k).mean(axis=(1, 3))
        zs = gaussian_filter(zs, sigma=max(1.0, sigma_m / (res * k)), mode="nearest")
        smooth = ndimage.zoom(zs, k, order=1, grid_mode=True, mode="nearest")[:h, :w]
    else:
        smooth = gaussian_filter(z, sigma=max(1.0, sigma_m / res), mode="nearest")
    return (np.where(z - smooth > p.max_cut_m, r.tunnel_per_km * res / 1000.0, 0.0),
            np.where(smooth - z > p.max_fill_m, r.viaduct_per_m * res, 0.0))


def build_cost_layers(feats, dem, water, p, r, res):
    h, w = dem.z.shape
    tf = Affine(res, 0, dem.x0, 0, -res, dem.y0)
    z = dem.z
    z = np.where(np.isnan(z), np.nanmedian(z), z)
    gy, gx = np.gradient(z, res)
    slope = np.hypot(gx, gy)
    base = (r.earth_per_km + r.drains_per_km + r.pway_per_km) * res / 1000.0
    L = {"base": base, "slope": slope, "tf": tf, "shape": (h, w)}
    L["nogo"] = _burn_nogo(_shapes(feats, {"nogo"}, lambda f: 1), (h, w), tf, res)
    L["caution"] = _burn(_shapes(feats, {"caution"}, lambda f: 1), (h, w), tf, False) > 0
    L["lulc"] = _burn(_shapes(feats, {"lulc"}, lambda f: f.attrs.get("weight")), (h, w), tf, False, fill=1.0)   # land-use weight, 1 = none
    ht = r.ht_crossing_each
    L["ht"] = _burn(_shapes(feats, {"ht"}, lambda f: ht.get(int(f.attrs.get("kv") or p.ht_unknown_kv), 0.0)), (h, w), tf, True)
    L["road"] = _burn(_shapes(feats, {"road"}, lambda f: r.rob_each if f.attrs.get("group") in ("NH", "SH") else r.rub_each), (h, w), tf, True)
    L["stream"] = _burn(_shapes(feats, {"stream_minor", "river_major"},
                                lambda f: float(f.attrs.get("width_m") or p.minor_default_span_m)
                                * (r.major_bridge_per_m if f.kind == "river_major" else r.minor_bridge_per_m)), (h, w), tf, True)
    # where the ground would need a tunnel (ridge above the local level by more than the cut limit) or a viaduct (valley below it by
    # more than the fill limit): the local level is the ground smoothed over gen_relief_sigma_m, i.e. where a line would run
    L["river"] = _burn(_shapes(feats, {"river_major", "stream_minor"}, lambda f: 1), (h, w), tf, True) > 0
    L["z"] = z
    L["tunnel"], L["viaduct"] = relief_layers(z, p.gen_relief_sigma_m, p, r, res)
    wm = np.zeros((h, w), dtype=bool)
    lk = np.zeros((h, w), dtype=bool)
    if water is not None:
        # a coarse cell is water if ANY point in it is water (one sample per cell would lose every arm or river narrower than the cell,
        # and the coarse search would find 'land' where there is none)
        k = int(min(5, max(1, math.ceil(res / 30.0))))
        tr = Transformer.from_crs(dem.crs, "EPSG:4326", always_xy=True)
        lakes = water.lake_mask(p.lake_min_width_m, p.lake_compactness_min)
        for i in range(k):
            for j in range(k):
                xs = dem.x0 + (np.arange(w) + (j + 0.5) / k) * res
                ys = dem.y0 - (np.arange(h) + (i + 0.5) / k) * res
                X, Y = np.meshgrid(xs, ys)
                lon, lat = tr.transform(X.ravel(), Y.ravel())
                wm |= water.at(lon, lat).reshape(h, w)
                lk |= lakes.at(lon, lat).reshape(h, w)
    L["wm"] = wm
    L["water"] = wm * (r.major_bridge_per_m * res)
    # lakes and reservoirs (broad, compact water bodies; see WaterMask.lake_mask) are never crossed. Rivers, however wide in flood, are not lakes.
    # the barrier is the lake plus a setback, so a route curves round it at a radius the line can take instead of hugging the shore
    # a viaduct is only for a river: where no river or water is near, a viaduct (a valley) is priced up so the line goes round or fills
    L["river_near"] = distance_transform_edt(~(L["river"] | wm)) * res < 400.0
    L["lake_dist"] = distance_transform_edt(~lk) * res if lk.any() else np.full(lk.shape, np.inf)
    L["lake"] = L["lake_dist"] < p.gen_lake_setback_m
    return L


def cost_array(L, p, slope_x=1.0, caution_x=1.0, lump_x=1.0, corridor=None, penalty=None, water_x=1.0, tunnel_x=1.0, apply_tier=True):
    mult = 1.0 + p.gen_slope_weight * slope_x * (L["slope"] / p.gen_slope_ref) ** 2
    mult = np.minimum(mult, p.gen_slope_cap)                       # one cap for every preset: steep land never costs more than 40x plain ground
    c = L["base"] * mult * np.where(L["caution"], p.gen_caution_mult * caution_x, 1.0)
    c = c + lump_x * (L["road"] + L["ht"] + L["stream"]) + lump_x * water_x * p.gen_water_mult * L["water"]
    c = c + tunnel_x * p.gen_tunnel_mult * (L["tunnel"] + L["viaduct"] * np.where(L["river_near"], 1.0, p.gen_valley_viaduct_mult))
    c = c + p.gen_house_mult * L["houses"]                         # houses in the 500 m corridor: R&R per house
    c = c * np.where(L["urban"], p.gen_urban_mult, 1.0)             # towns and cities: gone around
    c = c * L.get("lulc", 1.0)                                              # land-use weights (mca.lulc_weight): farmland, forest, built-up ...
    if penalty is not None:
        c = c * penalty
    if apply_tier and "tier_w" in L and np.isfinite(L["tier_w"]):
        c = np.where(L["cls_w"] > L["tier_w"], np.inf, c)        # ground first: classes heavier than the lightest tier that still connects A and B are not used
    c = np.where(L["lake"], np.inf, c)                           # lakes and reservoirs: always gone around
    c = np.where(L["nogo"], np.inf, c)
    if corridor is not None:
        c = np.where(corridor, c, np.inf)
    return c


def _nearest_free(c, rc, radius=60):
    r0, c0 = rc
    if np.isfinite(c[r0, c0]):
        return rc
    h, w = c.shape
    sub = c[max(0, r0 - radius):r0 + radius + 1, max(0, c0 - radius):c0 + radius + 1]
    idx = np.argwhere(np.isfinite(sub))
    if not len(idx):
        raise ValueError("point lies in a no-go area or outside the corridor")
    d = ((idx[:, 0] + max(0, r0 - radius) - r0) ** 2 + (idx[:, 1] + max(0, c0 - radius) - c0) ** 2)
    k = idx[int(np.argmin(d))]
    return (k[0] + max(0, r0 - radius), k[1] + max(0, c0 - radius))


def _taut_string(pts, path_rc, c, tf, res, slack, window_m=15000.0):
    """Pull the raster staircase tight. A raster path moves in 8 directions, so it zig-zags in 45 deg steps even across open ground.
    From each point, go straight to the farthest later point of the path that the straight segment can reach without touching an
    impassable cell and WITHOUT costing more than the raster path over the same stretch (+ slack): a straightening that is not
    cheaper is never taken, so the terrain, houses, roads and rivers that shaped the path are still respected."""
    P = np.asarray(pts, dtype=float)
    n = len(P)
    if n < 3 or c is None:
        return P
    rc = np.asarray(path_rc)
    step = np.hypot(*np.diff(P, axis=0).T)
    cv = c[rc[:, 0], rc[:, 1]]
    cum = np.concatenate([[0.0], np.cumsum(0.5 * (cv[:-1] + cv[1:]) * step)])      # cost of the raster path up to point k
    h, w = c.shape
    ds = res / 3.0

    def ok(i, j):
        d = float(np.hypot(*(P[j] - P[i])))
        m = max(2, int(d / ds) + 1)
        q = P[i] + (P[j] - P[i]) * np.linspace(0.0, 1.0, m)[:, None]
        cols = np.floor((q[:, 0] - tf.c) / tf.a).astype(int)
        rows = np.floor((q[:, 1] - tf.f) / tf.e).astype(int)
        if ((rows < 0) | (rows >= h) | (cols < 0) | (cols >= w)).any():
            return False
        v = c[rows, cols]
        if not np.isfinite(v).all():
            return False
        return float(0.5 * (v[:-1] + v[1:]).sum() * (d / (m - 1))) <= (1.0 + slack) * (cum[j] - cum[i]) + 1e-9

    win = max(8, int(window_m / res))
    out, i = [P[0]], 0
    while i < n - 1:
        jmax = min(n - 1, i + win)
        j = i + 1
        for jj in range(jmax, i + 1, -8):                      # coarse scan from far to near ...
            if ok(i, jj):
                j = jj
                for k in range(min(jj + 7, jmax), jj, -1):     # ... then refine upward: the farthest valid point
                    if ok(i, k):
                        j = k
                        break
                break
        out.append(P[j])
        i = j
    out[-1] = P[-1]
    return np.array(out)


def _repair_curves(co, p, rejects, max_pass=80):
    """An IP whose curve cannot hold the minimum radius (the neighbouring IPs are too close for the tangents) is moved part of the way
    towards the chord of its neighbours, which lowers its deflection, or removed. A change is kept only if it leaves fewer misfits and
    `rejects(new_coords)` (touches a no-go area / costs far more) is false. A and B never move."""
    def n_bad(c_):
        return sum(not f.ok for f in fit_curves(c_, p)) if len(c_) > 2 else 0

    cur, nb = co.copy(), n_bad(co)
    for _ in range(max_pass):
        if nb == 0:
            break
        progressed = False
        for f in [f for f in fit_curves(cur, p) if not f.ok]:
            v = f.vertex
            if v <= 0 or v >= len(cur) - 1:
                continue
            mid = (cur[v - 1] + cur[v + 1]) / 2.0
            for frac in (0.3, 0.55, 0.8, 1.0):
                trial = np.delete(cur, v, axis=0) if frac == 1.0 else cur.copy()
                if frac != 1.0:
                    trial[v] = cur[v] + (mid - cur[v]) * frac
                if rejects(trial):
                    continue
                k = n_bad(trial)
                if k < nb:
                    cur, nb, progressed = trial, k, True
                    break
            if progressed:
                break                                           # IP numbers changed: re-fit and start again
        if not progressed:
            break
    return cur, nb


def _hits_blocked(co, prep):
    """True if the polyline runs through a no-go area or lake cell of the band."""
    L, res = prep["L"], prep["res"]
    tf = L["tf"]
    if "_blocked" not in prep:
        prep["_blocked"] = np.asarray(L["nogo"], bool) | np.asarray(L["lake"], bool)
    blocked = prep["_blocked"]
    g = LineString(co)
    d = np.linspace(0.0, g.length, max(2, int(g.length / (res / 2.0))))
    q = shapely.line_interpolate_point(g, d)
    cols = np.floor((shapely.get_x(q) - tf.c) / tf.a).astype(int)
    rows = np.floor((shapely.get_y(q) - tf.f) / tf.e).astype(int)
    h, w = blocked.shape
    ok = (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)
    return bool(blocked[rows[ok], cols[ok]].any())


def _clear_structures(co, spans, p, hits=lambda c_: False, max_pass=60):
    """Make every bridge / ROB sit on one straight with structure_straight_extra_m of straight track either side, using the scorer's own curve fit.
    `spans` are the (from, to) chainages of the structures on the line `co`. The scorer takes the LARGEST radius that fits between two IPs, so a
    curve next to a structure can reach it from far off: a collinear vertex is put on the leg at exactly the clear distance, which caps the tangent
    there (it is not an IP: it turns nothing, and no curve is fitted at it). If that leaves the curve with no room, the IP is moved towards the chord
    of its neighbours or removed instead. A change is kept only if it leaves fewer clashes plus misfits and `hits(new_coords)` is false."""
    co = np.asarray(co, float)[:, :2]
    if len(co) < 3 or is_dense(co, p):
        return co
    extra = float(p.structure_straight_extra_m)
    ln0 = LineString(co)
    sites = [(ln0.interpolate(a_), ln0.interpolate(b_)) for a_, b_ in spans]

    def clashes(c_):
        ln = LineString(c_)
        iv = []
        for pa, pb in sites:
            x, y = ln.project(pa), ln.project(pb)
            iv.append((min(x, y) - extra, max(x, y) + extra))
        fits = fit_curves(c_, p)
        out = []
        for f in fits:
            if f.span is None:
                continue
            ts, st = f.span
            for lo, hi in iv:
                if ts < hi and st > lo:
                    out.append((f, lo, hi))                              # one entry per (curve, structure) pair, so that clearing one is progress
        return out, sum(not f.ok for f in fits)

    cl, nb = clashes(co)
    cur = co.copy()
    for _ in range(max_pass):
        if not cl:
            break
        cost_now = len(cl) + nb
        done = False
        for f, lo, hi in cl:
            v = f.vertex
            c = f.chainage_ip
            seg = np.hypot(*np.diff(cur, axis=0).T)
            trials = []
            if hi <= c and c - hi > 1.0 and seg[v - 1] > c - hi + 1.0:                      # the structure is behind the IP: cap the incoming leg
                u = (cur[v - 1] - cur[v]) / seg[v - 1]
                trials.append(np.insert(cur, v, cur[v] + u * (c - hi), axis=0))
            if lo >= c and lo - c > 1.0 and seg[v] > lo - c + 1.0:                          # ahead of the IP: cap the outgoing leg
                u = (cur[v + 1] - cur[v]) / seg[v]
                trials.append(np.insert(cur, v + 1, cur[v] + u * (lo - c), axis=0))
            for d_ in (60.0, 120.0, 250.0, 500.0, 900.0, 1500.0, 2500.0):                                   # slide the IP along one of its legs, away from the structure
                for k_, sign in ((v - 1, 1.0), (v - 1, -1.0), (v + 1, 1.0), (v + 1, -1.0)):
                    w_ = cur[k_] - cur[v]
                    n_ = float(np.hypot(*w_))
                    if n_ < d_ + 150.0 and sign > 0:
                        continue
                    t_ = cur.copy()
                    t_[v] = cur[v] + w_ / n_ * d_ * sign
                    if not hits(t_):
                        trials.append(t_)
            mid = (cur[v - 1] + cur[v + 1]) / 2.0
            for frac in (0.3, 0.55, 0.8, 1.0):
                t_ = np.delete(cur, v, axis=0) if frac == 1.0 else cur.copy()
                if frac != 1.0:
                    t_[v] = cur[v] + (mid - cur[v]) * frac
                if not hits(t_):
                    trials.append(t_)
            best = None
            for t_ in trials:
                c2, b2 = clashes(t_)
                k = len(c2) + b2
                if k < cost_now and (best is None or k < best[0]):
                    best = (k, t_, c2, b2)
            if best is not None:
                cur, cl, nb = best[1], best[2], best[3]
                done = True
                break
        if not done:
            break
    return cur


def _shape_line(path_rc, tf, a_xy, b_xy, p, blocked=None, cost=None):
    """Straighten the raster path into a polyline whose curves fit. A simplification that would cut a corner through a blocked cell
    (lake, reservoir, no-go area) is never accepted: a smaller tolerance is tried instead."""
    h, w = blocked.shape if blocked is not None else (0, 0)
    # distance from A (and B) to the nearest free cell of the path: the line must run that far from the exact point, whatever lies there
    r_a = float(np.hypot(*(np.asarray(tf @ (path_rc[0][1] + 0.5, path_rc[0][0] + 0.5)) - np.asarray(a_xy)))) + 2 * abs(tf.a) if blocked is not None else 0.0
    r_b = float(np.hypot(*(np.asarray(tf @ (path_rc[-1][1] + 0.5, path_rc[-1][0] + 0.5)) - np.asarray(b_xy)))) + 2 * abs(tf.a) if blocked is not None else 0.0
    if blocked is not None:                                     # the masks are padded (a polygon touching a cell blocks it): only a real incursion counts
        blocked = ndimage.binary_erosion(blocked, iterations=1, border_value=0)

    def hits_blocked(g):
        if blocked is None:
            return False
        d = np.linspace(0.0, g.length, max(2, int(g.length / (abs(tf.a) / 2.0))))
        pts = shapely.line_interpolate_point(g, d)
        cols = np.floor((shapely.get_x(pts) - tf.c) / tf.a).astype(int)
        rows = np.floor((shapely.get_y(pts) - tf.f) / tf.e).astype(int)
        ok = (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)
        hit = blocked[rows[ok], cols[ok]]
        if hit.any() and (r_a > 0 or r_b > 0):                   # a start / end point inside a no-go area cannot be helped: ignore that stretch
            x, y = shapely.get_x(pts)[ok], shapely.get_y(pts)[ok]
            hit = hit & (np.hypot(x - a_xy[0], y - a_xy[1]) > r_a) & (np.hypot(x - b_xy[0], y - b_xy[1]) > r_b)
        return bool(hit.any())

    pts = [tf @ (c + 0.5, r + 0.5) for r, c in path_rc]
    pts[0], pts[-1] = a_xy, b_xy
    staircase = LineString(pts)
    # the taut string follows the same route but without the grid's 45 deg steps; the smoothing and curve-fitting below start from it
    raw = LineString(_taut_string(pts, path_rc, cost, tf, abs(tf.a), p.gen_straighten_slack)) if cost is not None else staircase

    def smooth(line, sigma_m, step=50.0):
        """The raster path is a staircase; averaging its coordinates over ~sigma_m turns it into a gentle line (ends stay put)."""
        if sigma_m <= 0 or line.length < 4 * step:
            return line
        d = np.linspace(0.0, line.length, max(4, int(line.length / step)))
        q = shapely.line_interpolate_point(line, d)
        xy = np.column_stack([shapely.get_x(q), shapely.get_y(q)])
        sm = gaussian_filter1d(xy, sigma=sigma_m / step, axis=0, mode="nearest")
        w = np.clip(np.minimum(d, line.length - d) / (3.0 * sigma_m), 0.0, 1.0)[:, None]      # no smoothing at the ends: A and B stay exact
        return LineString(sm * w + xy * (1.0 - w))

    def line_cost(g):
        """Cost of a line on the generation cost surface (same trapezoid rule as the route search); inf if it touches an impassable cell."""
        res = abs(tf.a)
        m = max(2, int(g.length / (res / 2.0)) + 1)
        q = shapely.line_interpolate_point(g, np.linspace(0.0, g.length, m))
        cols = np.floor((shapely.get_x(q) - tf.c) / tf.a).astype(int)
        rows = np.floor((shapely.get_y(q) - tf.f) / tf.e).astype(int)
        if ((rows < 0) | (rows >= cost.shape[0]) | (cols < 0) | (cols >= cost.shape[1])).any():
            return float("inf")
        v = cost[rows, cols].copy()
        bad = ~np.isfinite(v)
        if bad.mean() > 0.01:                                   # more than a graze of an impassable cell
            return float("inf")
        if bad.any():
            v[bad] = np.median(v[~bad])
        return float(0.5 * (v[:-1] + v[1:]).sum() * (g.length / (m - 1)))

    taut_cost = line_cost(raw) if cost is not None else None

    def search(cap):
        """Smoothest first: the largest smoothing and the coarsest simplification (fewest IPs, longest tangents) that keeps clear of lakes and
        no-go areas, costs no more than `cap` (None = no limit) and leaves the fewest curves that cannot hold the minimum radius. The first
        of equally good ones wins, so ties go to the smoother line."""
        found = None
        for sigma in (900, 600, 400, 250, 120, 0):
            base = smooth(raw, sigma)
            if hits_blocked(base):
                continue
            for tol in (1800, 1200, 800, 500, 250, 120, 60):
                s_ = base.simplify(tol, preserve_topology=True)
                if hits_blocked(s_):
                    continue
                if cap is not None and line_cost(s_) > cap:
                    continue
                co = np.asarray(s_.coords)
                bad = sum(not f.ok for f in fit_curves(co, p)) if len(co) > 2 else 0
                if found is None or bad < found[1]:
                    found = (s_, bad, tol)
                if bad == 0:
                    break
            if found is not None and found[1] == 0:
                break
        return found

    cap = taut_cost * (1.0 + p.gen_smooth_slack) if taut_cost is not None else None
    best = search(cap)
    if best is None and cap is not None:                        # the cost guard rejected everything (terrain-following routes): smooth anyway
        cap = None
        best = search(None)
    if best is None:                                            # even the lightest simplification touches a lake: keep the (taut) path as it is
        best = (raw.simplify(10, preserve_topology=True), 0, 10)
    elif best[1] > 0:                                           # some curves cannot hold the minimum radius: flatten or drop the offending IPs
        co, bad = _repair_curves(np.asarray(best[0].coords), p, lambda co_: (hits_blocked(LineString(co_))
                                 or (cap is not None and line_cost(LineString(co_)) > cap)))
        best = (LineString(co), bad, best[2])
    return best


class NoRoute(ValueError):
    pass


def _res_for_halfwidth(w_km):
    """Grid size (m) of the coarse search at a given corridor half-width: the full 30 m of the terrain data up to +/-6 km, then coarser as the
    corridor gets wider (about 150 cells across the half-width), never coarser than 500 m. Wide areas cost little memory this way."""
    return 30.0 if w_km <= 6.0 else float(min(500.0, max(30.0, round(w_km * 1000.0 / 150.0, -1))))


def _prepare(conn, straight, width_km, p, r, dem_source, cache_dir, dem_provider, res=None, coarse=False, max_cells=MAX_CELLS):
    """Terrain, water and mapped features for a corridor of +/- width_km around a line (or lines), as cost layers.
    res: grid size in m (default: 30 m, coarser only if the corridor would exceed MAX_CELLS).
    coarse: for the wide first search: only terrain, water and no-go areas are loaded (no roads, streams, land use or buildings)."""
    bbox = corridor_bbox([straight], width_km)
    approx_cells = ((bbox[2] - bbox[0]) * 111000 * (bbox[3] - bbox[1]) * 111000) / 900.0
    if res is None:
        res = 30.0 if approx_cells <= max_cells else 30.0 * math.ceil(math.sqrt(approx_cells / max_cells))
    else:
        cells = approx_cells * (30.0 / res) ** 2
        if cells > max_cells:
            res = res * math.sqrt(cells / max_cells)
        if res < 30.0:
            res = 30.0 / max(1, int(round(30.0 / res)))                     # a whole fraction of the 30 m terrain cell
    dem_path, water_path = dem_provider(bbox, dem_source, cache_dir) if dem_provider else ensure_dem(bbox, dem_source, cache_dir, max(res, 30.0))
    dem = GridDEM.from_geotiff(str(dem_path))
    if res > dem.res + 1e-6:                                   # coarser grid requested for long corridors
        f = int(round(res / dem.res))
        if f > 1:
            h, w = (dem.z.shape[0] // f) * f, (dem.z.shape[1] // f) * f
            z = dem.z[:h, :w].reshape(h // f, f, w // f, f)
            dem = GridDEM(np.nanmean(z, axis=(1, 3)), dem.x0, dem.y0, dem.res * f, None, dem.crs)
    elif res < dem.res - 1e-6:                                   # finer than the terrain data: resample the ground (bilinear), keep all vector detail
        f = int(round(dem.res / res))
        z = np.where(np.isnan(dem.z), np.nanmedian(dem.z), dem.z)
        dem = GridDEM(ndimage.zoom(z, f, order=1, grid_mode=True, mode="nearest"), dem.x0, dem.y0, dem.res / f, None, dem.crs)
    res = dem.res
    water = WaterMask.from_geotiff(str(water_path)) if water_path else None
    straight_m = project(straight, "EPSG:4326", dem.crs)
    corridor_poly = straight_m.buffer(width_km * 1000.0)
    area_wgs = project(corridor_poly, dem.crs, "EPSG:4326")
    feats = repo.load_nogo_area(conn, area_wgs, dem.crs) if coarse else repo.load_features_area(conn, area_wgs, dem.crs)
    L = build_cost_layers(feats, dem, water, p, r, res)
    if coarse:
        bgrid = None
        L["houses"] = np.zeros(L["shape"], dtype="float32")
        L["urban"] = np.zeros(L["shape"], dtype=bool)
    else:
        bgrid = repo.load_building_grid(conn, tuple(bbox), p)                # houses and street ways of the whole corridor
    corridor = rasterize([(corridor_poly, 1)], out_shape=L["shape"], transform=L["tf"], fill=0, all_touched=True, dtype="uint8") > 0
    return {"dem": dem, "L": L, "corridor": corridor, "res": res, "water": water is not None, "water_obj": water, "buildings": bgrid}


def _route(prep, L, a_xy, b_xy, p, preset, penalty=None):
    """One least-cost route for a preset. Raises NoRoute if A and B are cut off."""
    dem, corridor, res = prep["dem"], prep["corridor"], prep["res"]
    inv = ~L["tf"]
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    _, sx, cx, lx, wx, tx = preset
    c = cost_array(L, p, sx, cx, lx, corridor, penalty, wx, tx)
    c0 = cost_array(L, p, sx, cx, lx, corridor, penalty, wx, tx, apply_tier=False)      # same, without the ground-first block: used to shape the line
    try:
        s_rc, e_rc = _nearest_free(c, rc(a_xy)), _nearest_free(c, rc(b_xy))
    except ValueError as e:
        raise NoRoute(str(e)) from e
    mcp = MCP_Geometric(c, fully_connected=True)
    cum, _ = mcp.find_costs([s_rc], [e_rc])
    proxy = float(cum[e_rc])
    if not np.isfinite(proxy):
        raise NoRoute("no route exists between A and B inside the corridor")
    path = mcp.traceback(e_rc)
    # The lake setback is a design margin (room to curve round a lake at a radius the line can take), not a barrier. The route search keeps out of
    # all of it; the straightening and smoothing may cut into its OUTER half (so a line no longer follows the ragged pixel edge of the margin)
    # but never within half the setback of a lake, nor into a no-go area.
    setback = float(L.get("setback_m", p.gen_lake_setback_m))
    hard = L["nogo"] | (L["lake_dist"] < 0.5 * setback)
    ring = L["lake"] & ~hard & corridor & ~np.isfinite(c0)
    c_eval = c0.copy()
    if ring.any() and np.isfinite(c0).any():
        c_eval[ring] = float(np.median(c0[np.isfinite(c0)]))
    line, bad, tol = _shape_line(path, L["tf"], a_xy, b_xy, p, hard, c_eval)
    idx = tuple(np.array(path).T)
    lake_cells = int(L["lake"][idx].sum())
    return {"line_m": line, "proxy": proxy, "bad": bad, "tol": tol, "tier_w": L.get("tier_w"), "lake_km": round(lake_cells * res / 1000.0, 1),
            "rc_cells": len(path)}


# ---------------------------------------------------------------------------------------------------------------- GPU engine
def _nearest_free_t(c, rc, radius=60):
    """Nearest passable cell to rc on a device cost tensor (searched in a window; only the window is copied to the host)."""
    r0, c0 = rc
    h, w = c.shape
    ra, ca = max(0, r0 - radius), max(0, c0 - radius)
    sub = torch.isfinite(c[ra:r0 + radius + 1, ca:c0 + radius + 1]).cpu().numpy()
    idx = np.argwhere(sub)
    if not len(idx):
        raise ValueError("A or B is inside an impassable area (lake or no-go) with no free ground within 60 cells")
    k = int(np.argmin(((idx + (ra, ca) - (r0, c0)) ** 2).sum(axis=1)))
    return int(idx[k][0] + ra), int(idx[k][1] + ca)


def _variant_tensors(prep, L):
    """Layer tensors of one variant: the corridor's tensors (made once) with this variant's relief and lake layers swapped in."""
    base = prep.get("T")
    if base is None:
        base = prep["T"] = gfield.layers_to_device(prep["L"], prep["corridor"])
    T = dict(base)
    dev = base["slope"].device
    for k in ("tunnel", "viaduct", "lake"):
        if L[k] is not prep["L"][k]:
            a = np.asarray(L[k])
            T[k] = torch.as_tensor(a if a.dtype == bool else a.astype("float32"), device=dev)
    return T


def _structure_distance(prep, L, p):
    """Distance (m, on the device) from every cell to the nearest place where a bridge, viaduct, tunnel or ROB would be: a river or stream,
    water, a ridge or valley that needs a tunnel or viaduct, or a main road. A curve must keep structure_straight_extra_m clear of these."""
    T = _variant_tensors(prep, L)
    # every mapped stream and road counts: the scorer puts a minor bridge on each stream and a ROB on each road that is not on a fill
    m = T["river"] | T["stream"].gt(0) | T["water"].gt(0) | T["tunnel"].gt(0) | T["viaduct"].gt(0) | T["road"].gt(0)
    m = m & T["corridor"]
    mm = m.cpu().numpy()
    if not mm.any():
        return None
    return torch.as_tensor(distance_transform_edt(~mm).astype("float32") * prep["res"], device=m.device)


def _hits_mask(co, blocked, tf, res):
    """True if the polyline passes through a blocked cell of the mask."""
    g = LineString(co)
    d = np.linspace(0.0, g.length, max(2, int(g.length / (res / 2.0))))
    q = shapely.line_interpolate_point(g, d)
    cols = np.floor((shapely.get_x(q) - tf.c) / tf.a).astype(int)
    rows = np.floor((shapely.get_y(q) - tf.f) / tf.e).astype(int)
    h, w = blocked.shape
    ok = (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)
    return bool(blocked[rows[ok], cols[ok]].any())


def _simplify_clear(xy, blocked, tf, res):
    """Simplify a raster route as far as no leg touches a blocked cell (coarsest tolerance that is still clear; the route itself if none)."""
    line = LineString(xy)
    h, w = blocked.shape

    def clear(g):
        d = np.linspace(0.0, g.length, max(2, int(g.length / (res / 2.0))))
        q = shapely.line_interpolate_point(g, d)
        cols = np.floor((shapely.get_x(q) - tf.c) / tf.a).astype(int)
        rows = np.floor((shapely.get_y(q) - tf.f) / tf.e).astype(int)
        ok = (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)
        return not blocked[rows[ok], cols[ok]].any()

    for tol in (40, 25, 15, 8, 4, 2):
        g = line.simplify(tol * res, preserve_topology=True)
        if clear(g):
            return np.asarray(g.coords)
    return np.asarray(xy)


def _least_cost_path(c, s_rc, e_rc, p, res):
    """(cost, cell path from s_rc to e_rc) on the device cost grid c. With gen_heading_search the search runs on (cell, heading): a change of
    direction costs as much as gen_ip_equiv_m of ordinary line plus gen_turn_rad_equiv_m per radian, so the route keeps straight where it can.
    The cost then includes those turn prices. The path is None when e_rc cannot be reached."""
    if p.gen_heading_search:
        fin = c[torch.isfinite(c)]
        cpm = (float(fin.median()) if fin.numel() else 1.0) / res                # cost of one metre of ordinary ground
        del fin
        fixed, step = cpm * float(p.gen_ip_equiv_m), cpm * float(p.gen_turn_rad_equiv_m) * math.pi / 4.0
        d, cg = gheading.solve_h(c, e_rc, fixed, step)
        cost = float(d[:, s_rc[0], s_rc[1]].min())
        if not cost < gfield.LIMIT:
            del d, cg
            return cost, None
        dn, cn = d.cpu().numpy(), cg.cpu().numpy()
        del d, cg
        return cost, gheading.descend_h(dn, cn, s_rc, fixed, step)
    d = gfield.solve(c, e_rc)
    cost = float(d[s_rc])
    if not cost < gfield.LIMIT:
        del d
        return cost, None
    path = gfield.descend(d.cpu().numpy(), None, s_rc)
    del d
    return cost, path


def _route_gpu(prep, L, a_xy, b_xy, p, preset, penalty=None):
    """One least-cost route for a preset on the device: exact distance field from B, the raster route down it, then the route as a
    short list of valid intersection points (gpu.ips). Raises NoRoute if A and B are cut off."""
    res, tf = prep["res"], L["tf"]
    T = _variant_tensors(prep, L)
    _, sx, cx, lx, wx, tx = preset
    c = gfield.cost_tensor(T, p, sx, cx, lx, wx, tx, tier_w=L.get("tier_w"))
    inv = ~tf
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    try:
        s_rc, e_rc = _nearest_free_t(c, rc(a_xy)), _nearest_free_t(c, rc(b_xy))
    except ValueError as e:
        raise NoRoute(str(e)) from e
    proxy, path = _least_cost_path(c, s_rc, e_rc, p, res)
    if path is None:
        raise NoRoute("no route exists between A and B inside the corridor")
    xy = np.array([tf @ (cc + 0.5, rr + 0.5) for rr, cc in path], dtype=float)
    xy[0], xy[-1] = a_xy, b_xy
    # the surface the IPs are laid on: tier-blocked as above, but the outer half of a lake's setback is a design margin the line may cut into
    setback = float(L.get("setback_m", p.gen_lake_setback_m))
    hard = T["nogo"] | (T["lake_dist"] < 0.5 * setback)
    c0 = gfield.cost_tensor(T, p, sx, cx, lx, wx, tx, apply_tier=False)
    ring = T["lake"] & ~hard & T["corridor"] & ~torch.isfinite(c0)
    fin = c[torch.isfinite(c)]
    med = float(fin.median()) if fin.numel() else 1.0
    c_dp = torch.where(ring, med, c)
    del c0, ring, fin
    for xy_ in (a_xy, b_xy):                                    # a station inside a no-go area cannot be helped: free a patch round it
        r0, c0_ = rc(xy_)
        rad = int(math.ceil((p.urban_endpoint_exempt_m if p.urban_endpoint_exempt_m < 400 else 400) / res)) + 3
        ra, ca = max(0, r0 - rad), max(0, c0_ - rad)
        sub = c_dp[ra:r0 + rad + 1, ca:c0_ + rad + 1]
        rr, cc = torch.meshgrid(torch.arange(sub.shape[0], device=c.device), torch.arange(sub.shape[1], device=c.device), indexing="ij")
        near = ((rr + ra - r0) ** 2 + (cc + ca - c0_) ** 2) <= (3 * 3) ** 2
        sub[near & ~torch.isfinite(sub)] = med
    sdist = _structure_distance(prep, L, p)
    coords, info, mode, why = None, None, "raster", ""
    wide = [0.0, -40.0, 40.0, -100.0, 100.0, -250.0, 250.0, -600.0, 600.0, -1200.0, 1200.0]      # metres either side of the raster route
    # Keeping every structure on a straight matters more than keeping the IPs close to the raster route. Soft mode (a misfit is priced, never
    # forbidden) finds the valid solution whenever there is one, so it is tried straight away, near the raster route first (cheap), then wider;
    # an attempt is accepted as soon as it has no misfit curve and touches no blocked cell. The no-structure-rule attempts come last.
    blocked_np = (~torch.isfinite(c_dp)).cpu().numpy()
    steps = [("near", "struct", {"soft": True}, sdist), ("wide", "struct", {"offsets_m": wide, "soft": True}, sdist),
             ("near", "free", {"soft": True}, None), ("wide", "free", {"offsets_m": wide, "soft": True}, None)]
    best_try = None
    for name, sname, kw, sd in steps:
        if sname == "free" and best_try is not None:              # the no-structure-rule attempts are only for when the structure rule leaves no chain at all
            break
        try:
            co_, info_ = gips.optimise_ips(xy, c_dp, tf, res, p, struct_dist=sd, struct_extra=float(p.structure_straight_extra_m), **kw)
        except ValueError as e:
            why = str(e)
            continue
        nbad = sum(not f.ok for f in fit_curves(co_, p)) if len(co_) > 2 else 0
        hit = _hits_mask(co_, blocked_np, tf, res)
        key = (hit, nbad)
        if best_try is None or key < best_try[0]:
            best_try = (key, co_, info_, f"{name}+{sname}")
        if key == (False, 0):
            break
    if best_try is not None:
        _, coords, info, mode = best_try
    if coords is None:                                           # no chain of valid IPs: the raster route, simplified as far as it stays off every blocked cell
        coords = _simplify_clear(xy, blocked_np, tf, res)
    line = LineString(coords)
    bad = sum(not f.ok for f in fit_curves(coords, p)) if len(coords) > 2 else 0
    lake_cells = int(L["lake"][tuple(np.array(path).T)].sum())
    del c, c_dp, sdist, T
    torch.cuda.empty_cache() if torch.cuda.is_available() else None
    return {"line_m": line, "proxy": proxy, "bad": bad, "tol": 0, "tier_w": L.get("tier_w"), "lake_km": round(lake_cells * res / 1000.0, 1),
            "rc_cells": len(path), "ips_mode": mode, "ips_why": why if mode == "raster" else ""}



def _same_route(a, b, tol_m=250.0):
    """True when two routes follow (nearly) the same path: every sampled point of one is within tol_m of the other."""
    n = int(min(3000, max(40, max(a.length, b.length) / 400.0)))        # a point every ~400 m: a long route that differs in one stretch is not 'the same'
    pa = [a.interpolate(t, normalized=True) for t in np.linspace(0, 1, n)]
    pb = [b.interpolate(t, normalized=True) for t in np.linspace(0, 1, n)]
    return max(max(q.distance(b) for q in pa), max(q.distance(a) for q in pb)) < tol_m


def add_building_layers(prep, a_lonlat, b_lonlat, p, r):
    """Houses (R&R per cell step) and towns / cities (to go round, except near A and B where the stations are) on the cost grid."""
    dem, L, res, g = prep["dem"], prep["L"], prep["res"], prep["buildings"]
    h, w = L["shape"]
    xs = dem.x0 + (np.arange(w) + 0.5) * res
    ys = dem.y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    lon, lat = Transformer.from_crs(dem.crs, "EPSG:4326", always_xy=True).transform(X.ravel(), Y.ravel())
    dens = g.sample(g.density(100.0), lon, lat).reshape(h, w)                # buildings per km2
    # houses a corridor of corridor_width_m takes per cell-length of line = density x (width x res); R&R per house
    L["houses"] = (dens / 1e6) * p.corridor_width_m * res * p.r_and_r_per_house_cr
    urban = g.sample(g.urban_mask(p)[0], lon, lat).reshape(h, w)
    for lonlat in (a_lonlat, b_lonlat):                                      # stations are in towns: no avoidance near A and B
        x, y = Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True).transform(*lonlat)
        urban &= np.hypot(X - x, Y - y) > p.urban_endpoint_exempt_m
    L["urban"] = urban


WATER_BASE = 1000.0          # class weights of water sit above every land class; a wider water body weighs more (crossed last)
WATER_STEPS = (250.0, 500.0, 1000.0, 2000.0, 3000.0)       # local width of the water (m) where its weight steps up


def add_class_tiers(prep, a_xy, b_xy, p):
    """One weight per cell, the heaviest of: its land-use class, caution area (forest ...), town / city, and water (by how wide the water is
    at that cell: a reservoir's open water weighs more than a river or the narrow arm of a reservoir, and water wider than the longest
    allowed bridge weighs most). Cells near A and B are plain ground (stations are in towns)."""
    L, res = prep["L"], prep["res"]
    h, w = L["shape"]
    tf = L["tf"]
    cls = np.asarray(L.get("lulc", np.ones((h, w))), dtype="float32").copy()
    cls = np.maximum(cls, np.where(L["caution"], p.gen_caution_mult, 1.0).astype("float32"))
    if "urban" in L:
        cls = np.maximum(cls, np.where(L["urban"], p.gen_urban_mult, 1.0).astype("float32"))
    wm = L["wm"]
    if wm.any():
        diam = 2.0 * ndimage.distance_transform_edt(wm) * res                       # widest circle of water through each water cell
        step = np.digitize(diam, WATER_STEPS).astype("float32")
        ww = WATER_BASE + 100.0 * step + np.where(diam > p.bridge_max_major_m, WATER_BASE, 0.0)
        cls = np.maximum(cls, np.where(wm, ww, 1.0).astype("float32"))
    xs = tf.c + (np.arange(w) + 0.5) * tf.a
    ys = tf.f + (np.arange(h) + 0.5) * tf.e
    X, Y = np.meshgrid(xs, ys)
    for xy in (a_xy, b_xy):
        cls[np.hypot(X - xy[0], Y - xy[1]) <= p.urban_endpoint_exempt_m] = 1.0
    L["cls_w"] = cls


def _lowest_tier(L, p, corridor, a_xy, b_xy):
    """The lowest class weight W such that A and B are still joined using only cells of weight <= W (and never a lake or no-go area).
    Found by bisection over the weights that occur (a connectivity test is cheap). inf if A and B are not joined at all."""
    c0 = cost_array(L, p, corridor=corridor, apply_tier=False)
    ok = np.isfinite(c0)
    inv = ~L["tf"]
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    try:
        a_rc, b_rc = _nearest_free(c0, rc(a_xy)), _nearest_free(c0, rc(b_xy))
    except ValueError:
        return float("inf")
    tiers = np.unique(L["cls_w"][ok])

    def joined(t):
        lab, _ = ndimage.label(ok & (L["cls_w"] <= t), structure=np.ones((3, 3)))
        return lab[a_rc] > 0 and lab[a_rc] == lab[b_rc]

    if not joined(tiers[-1]):
        return float("inf")
    lo, hi = 0, len(tiers) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if joined(tiers[mid]):
            hi = mid
        else:
            lo = mid + 1
    return float(tiers[lo])


def tier_name(w, p):
    """The heaviest kind of ground a route had to use, in words."""
    if not np.isfinite(w):
        return "no route"
    if w >= 2 * WATER_BASE:
        return "wide open water (unavoidable)"
    if w >= WATER_BASE:
        return f"water up to about {WATER_STEPS[min(int((w - WATER_BASE) // 100), len(WATER_STEPS) - 1)]:g} m wide (unavoidable)"
    if w >= p.gen_urban_mult:
        return "built-up land (unavoidable)"
    return "open ground only" if w <= 1.0001 else f"land-use classes up to weight {w:g}"


def _min_cost_cell(prep, p, tier):
    """The cheapest cell of the wide-search cost surface (balanced preset), used for the lower bound on any route outside the searched width."""
    T = gfield.layers_to_device(prep["L"], prep["corridor"])
    c = gfield.cost_tensor(T, p, *PRESETS[0][1:], tier_w=tier)
    fin = c[torch.isfinite(c)]
    v = float(fin.min()) if fin.numel() else 0.0
    del T, c, fin
    return v


def _gateway_routes(prep, T, a_xy, b_xy, tier, p, say=None):
    """Where does a route HAVE to cross water, and where is the best place to do it?
    With the cost field from A (dA) and from B (dB), V = dA + dB is the cost of the best route through each cell. Water cells whose V is within
    gen_gateway_margin of the best route are the candidate crossing places (gateways): neighbouring ones merge, and each group is represented by
    its cheapest cell. A route is then found for each of the best gen_gateways places, with every other crossing of THAT water forbidden, so the
    alternatives differ in where the water is crossed. Returns (list of (line in map coordinates, V), info list). Empty when the best route
    stays on dry ground: then nothing has to be crossed."""
    L, res = prep["L"], prep["res"]
    tf = L["tf"]
    inv = ~tf
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    bal = PRESETS[0]
    c = gfield.cost_tensor(T, p, bal[1], bal[2], bal[3], bal[4], bal[5], tier_w=tier)
    try:
        s_rc, e_rc = _nearest_free_t(c, rc(a_xy)), _nearest_free_t(c, rc(b_xy))
    except ValueError:
        return [], []
    dB = gfield.solve(c, e_rc)
    dA = gfield.solve(c, s_rc)
    V = dA + dB
    vb = float(V[s_rc])
    water = (T["water"] > 0)
    if not vb < gfield.LIMIT or not bool(water.any()):
        return [], []
    dBn, dAn = dB.cpu().numpy(), dA.cpu().numpy()
    del dA, dB
    path = gfield.descend(dBn, None, s_rc)
    wn = water.cpu().numpy()
    if not wn[tuple(np.array(path).T)].any():                   # the best route never touches water: nothing is unavoidable
        return [], []
    margin = float(p.gen_gateway_margin)
    zone = (water & (V <= (1.0 + margin) * vb)).cpu().numpy()
    vn = V.cpu().numpy()
    del V
    lab, n = ndimage.label(zone, structure=np.ones((3, 3)))
    if n == 0:
        return [], []
    idx = range(1, n + 1)
    vals = np.asarray(ndimage.minimum(vn, lab, idx))
    pos = ndimage.minimum_position(vn, lab, idx)
    sep = max(8000.0, 6.0 * res)                                # two crossing places closer than this are one place: alternatives must differ
    xy_of = lambda k: np.array(tf @ (pos[k][1] + 0.5, pos[k][0] + 0.5))
    order = []
    for k in np.argsort(vals):
        if all(float(np.hypot(*(xy_of(k) - xy_of(j)))) >= sep for j in order):
            order.append(int(k))
        if len(order) >= max(1, int(p.gen_gateways)):
            break
    routes, info = [], []
    for k in order:
        r0, c0 = pos[k]
        gx, gy = xy_of(k)
        info.append({"x": float(gx), "y": float(gy), "v_cost": float(vals[k]), "v_vs_best": round(float(vals[k]) / vb, 3)})
        # the cheapest route THROUGH this crossing place: down the field from A to it, then down the field from B (no further solve)
        to_a = gfield.descend(dAn, None, (r0, c0))               # the place -> A
        to_b = gfield.descend(dBn, None, (r0, c0))               # the place -> B
        cells = to_a[::-1] + to_b[1:]
        if len(cells) < 2:
            continue
        pts = [tuple(tf @ (cc + 0.5, rr + 0.5)) for rr, cc in cells]
        pts[0], pts[-1] = tuple(a_xy), tuple(b_xy)
        routes.append((LineString(pts).simplify(res, preserve_topology=True), float(vals[k])))
    return routes, info


def _coarse_search_gw(conn, a_lonlat, b_lonlat, straight, corridor_km, p, r, dem_source, cache_dir, dem_provider, say, cancelled, f0, f1):
    """The wide first search of the GPU engine, with no ceiling on the corridor width.
    The half-width grows (x2.2) and the grid coarsens with it (30 ... 500 m). At each width: which is the lightest ground (open land ... narrow
    water, wide water) that still joins A and B, and what does the best route cost? The search stops
      - at the first width where plain ground joins A and B (ground first: nothing is bridged if it need not be), or
      - when gen_widen_patience widenings in a row have brought no lighter ground and no cheaper route (widening has stopped paying), or
      - when the next width would not fit the device (a hardware limit, not a corridor limit).
    At the best width, the places where water has to be crossed are found (_gateway_routes) and a heading-aware route is found for each preset
    and for each of the best crossing places. Returns the same as _coarse_search."""
    levels, best, misses = [], None, 0
    w = float(corridor_km)
    L_km = math.hypot((a_lonlat[0] - b_lonlat[0]) * math.cos(math.radians(a_lonlat[1])), a_lonlat[1] - b_lonlat[1]) * 111.0
    budget = gdevice.cell_budget(120e6)
    bal = PRESETS[0]
    i = 0
    while True:
        if cancelled():
            raise Cancelled()
        res = _res_for_halfwidth(w)
        budget = min(budget, gdevice.cell_budget(120e6))                       # re-read: other programs may have taken memory since
        if i and (2 * w * 1000.0 / res) * ((L_km + 2 * w) * 1000.0 / res) > budget or (i and gdevice.ram_available_gb() < 12.0):
            levels.append({"half_width_km": w, "grid_m": round(res), "heaviest_ground": "not searched: more than the memory available holds"})
            break
        say(f0 + (f1 - f0) * min(0.9, 0.12 * i), f"Looking for a way over open ground: ±{w:g} km on a {res:g} m grid")
        try:
            prep = _prepare(conn, straight, w, p, r, dem_source, cache_dir, dem_provider, res=res, coarse=True)
        except Exception as e:                                   # data not available / too big: work with what has been searched
            levels.append({"half_width_km": w, "grid_m": round(res), "heaviest_ground": f"not searched: {type(e).__name__}"})
            if best is None and i == 0:
                raise
            break
        crs = prep["dem"].crs
        a_xy = project(Point(a_lonlat), "EPSG:4326", crs).coords[0]
        b_xy = project(Point(b_lonlat), "EPSG:4326", crs).coords[0]
        add_class_tiers(prep, a_xy, b_xy, p)
        tier = _lowest_tier(prep["L"], p, prep["corridor"], a_xy, b_xy)
        cost = float("inf")
        if np.isfinite(tier):
            T = gfield.layers_to_device(prep["L"], prep["corridor"])
            c = gfield.cost_tensor(T, p, bal[1], bal[2], bal[3], bal[4], bal[5], tier_w=tier)
            inv = ~prep["L"]["tf"]
            rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
            try:
                s_rc, e_rc = _nearest_free_t(c, rc(a_xy)), _nearest_free_t(c, rc(b_xy))
                d = gfield.solve(c, e_rc)
                cost = float(d[s_rc])
                del d
            except ValueError:
                pass
            del c, T
        levels.append({"half_width_km": w, "grid_m": round(prep["res"]), "heaviest_ground": tier_name(tier, p),
                       "cost": None if not cost < gfield.LIMIT else round(cost, 1)})
        if np.isfinite(tier) and cost < gfield.LIMIT:
            cmin = float(c_min) / prep["res"] if (c_min := _min_cost_cell(prep, p, tier)) else 0.0
            lb = cmin * math.hypot(L_km * 1000.0, 2.0 * w * 1000.0)       # no route that leaves this width is shorter than A -> edge -> B, at the cheapest ground
            levels[-1]["lower_bound_outside"] = round(lb, 1)
            if best is not None and lb >= min(cost, best[4]) and tier >= best[0]:
                levels[-1]["note"] = "wider routes cannot be cheaper"
                best_stop = True
            else:
                best_stop = False
        else:
            best_stop = False
        better = np.isfinite(tier) and (best is None or tier < best[0] or (tier == best[0] and cost < 0.98 * best[4]))
        if better:
            best, misses = (tier, w, prep, (a_xy, b_xy), cost), 0
        else:
            misses += 1
            del prep
        if np.isfinite(tier) and tier < WATER_BASE:
            break                                                # plain ground joins A and B
        if best is not None and (misses >= int(p.gen_widen_patience) or best_stop):
            break
        w = round(w * 2.2, 1)
        i += 1
    if best is None:
        return None, levels, None, float("inf")
    tier, w, prep, (a_xy, b_xy), _ = best
    L, res, crs = prep["L"], prep["res"], prep["dem"].crs
    L["tier_w"] = tier
    inv = ~L["tf"]
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    T = gfield.layers_to_device(L, prep["corridor"])
    say(f1 - 0.02, "Finding where water has to be crossed")
    gates, ginfo = _gateway_routes(prep, T, a_xy, b_xy, tier, p)
    routes = []
    for preset in PRESETS:
        c = gfield.cost_tensor(T, p, preset[1], preset[2], preset[3], preset[4], preset[5], tier_w=tier)
        try:
            s_rc, e_rc = _nearest_free_t(c, rc(a_xy)), _nearest_free_t(c, rc(b_xy))
        except ValueError:
            continue
        cost_, cells = _least_cost_path(c, s_rc, e_rc, p, res)
        del c
        if cells is None:
            continue
        pts = [tuple(L["tf"] @ (cc + 0.5, rr + 0.5)) for rr, cc in cells]
        pts[0], pts[-1] = tuple(a_xy), tuple(b_xy)
        routes.append((cost_, LineString(pts).simplify(res, preserve_topology=True)))
    for line, cost_ in gates:
        routes.append((cost_, line))
    routes.sort(key=lambda t: t[0])                              # cheapest coarse route first: the detailed search of a long route follows the first few
    uniq = []
    for _, line in routes:
        if not any(_same_route(line, o, tol_m=max(250.0, 3.0 * res)) for o in uniq):
            uniq.append(line)
    if not uniq:
        return None, levels, None, float("inf")
    for lv in levels:
        if lv["half_width_km"] == w:
            lv["gateways"] = [{**g, "lon_lat": [round(v, 5) for v in project(Point(g["x"], g["y"]), crs, "EPSG:4326").coords[0]]} for g in ginfo]
            lv["chosen"] = True
    return [project(l, crs, "EPSG:4326") for l in uniq], levels, w, tier


def _coarse_search(conn, a_lonlat, b_lonlat, straight, corridor_km, p, r, dem_source, cache_dir, dem_provider, say, cancelled, f0, f1, engine="classic"):
    """The wide first search. The corridor half-width grows (x2.2) from corridor_km up to gen_corridor_max_km and the grid gets coarser with it
    (30 m ... 500 m), so a wide area is looked at with little memory. At each width: which is the lightest kind of ground (open land, farmland,
    ..., narrow water, wide water) that still joins A and B? As soon as open ground does, the search stops; otherwise the width with the lightest
    ground wins (the narrower on a tie). Returns (routes, levels, half_width_km, tier): a coarse least-cost route per preset at the best width,
    as lines in WGS84, for the detailed search to refine; routes is None if A and B cannot be joined at any width."""
    if engine == "gpu":
        return _coarse_search_gw(conn, a_lonlat, b_lonlat, straight, corridor_km, p, r, dem_source, cache_dir, dem_provider, say, cancelled, f0, f1)
    widths = [float(corridor_km)]
    while widths[-1] < p.gen_corridor_max_km:
        widths.append(min(float(p.gen_corridor_max_km), round(widths[-1] * 2.2, 1)))
    levels, best = [], None
    for i, w in enumerate(widths):
        if cancelled():
            raise Cancelled()
        res = _res_for_halfwidth(w)
        say(f0 + (f1 - f0) * i / (len(widths) + 1), f"Looking for a way over open ground: ±{w:g} km on a {res:g} m grid")
        prep = _prepare(conn, straight, w, p, r, dem_source, cache_dir, dem_provider, res=res, coarse=True)
        crs = prep["dem"].crs
        a_xy = project(Point(a_lonlat), "EPSG:4326", crs).coords[0]
        b_xy = project(Point(b_lonlat), "EPSG:4326", crs).coords[0]
        add_class_tiers(prep, a_xy, b_xy, p)
        tier = _lowest_tier(prep["L"], p, prep["corridor"], a_xy, b_xy)
        levels.append({"half_width_km": w, "grid_m": round(prep["res"]), "heaviest_ground": tier_name(tier, p)})
        if np.isfinite(tier) and (best is None or tier < best[0]):
            best = (tier, w, prep, a_xy, b_xy)
        if np.isfinite(tier) and tier < WATER_BASE:
            break
        del prep
    if best is None:
        return None, levels, None, float("inf")
    tier, w, prep, a_xy, b_xy = best
    L, res, crs = prep["L"], prep["res"], prep["dem"].crs
    L["tier_w"] = tier
    inv = ~L["tf"]
    rc = lambda xy: tuple(int(v) for v in (inv @ xy)[::-1])
    routes = []
    T = gfield.layers_to_device(L, prep["corridor"]) if engine == "gpu" else None
    for preset in PRESETS:
        if engine == "gpu":
            c = gfield.cost_tensor(T, p, preset[1], preset[2], preset[3], preset[4], preset[5], tier_w=tier)
            try:
                s_rc, e_rc = _nearest_free_t(c, rc(a_xy)), _nearest_free_t(c, rc(b_xy))
            except ValueError:
                continue
            d = gfield.solve(c, e_rc)
            if not float(d[s_rc]) < gfield.LIMIT:
                continue
            pts = [tuple(L["tf"] @ (cc + 0.5, rr + 0.5)) for rr, cc in gfield.descend(d.cpu().numpy(), None, s_rc)]
            del d
        else:
            c = cost_array(L, p, preset[1], preset[2], preset[3], prep["corridor"], None, preset[4], preset[5])
            try:
                s_rc, e_rc = _nearest_free(c, rc(a_xy)), _nearest_free(c, rc(b_xy))
            except ValueError:
                continue
            mcp = MCP_Geometric(c, fully_connected=True)
            cum, _ = mcp.find_costs([s_rc], [e_rc])
            if not np.isfinite(cum[e_rc]):
                continue
            pts = [tuple(L["tf"] @ (cc + 0.5, rr + 0.5)) for rr, cc in mcp.traceback(e_rc)]
        pts[0], pts[-1] = tuple(a_xy), tuple(b_xy)
        line = LineString(pts).simplify(res, preserve_topology=True)
        if not any(_same_route(line, o, tol_m=max(250.0, 3.0 * res)) for o in routes):
            routes.append(line)
    if not routes:
        return None, levels, None, float("inf")
    return [project(l, crs, "EPSG:4326") for l in routes], levels, w, tier


def _candidates(prep, a_xy, b_xy, p, r, say, cancelled, f0, f1, quick=False):
    """Many different routes: every preset at several ground-relief scales (the scale decides what counts as a ridge that needs
    a tunnel). Identical routes are dropped."""
    L0, res = prep["L"], prep["res"]
    add_class_tiers(prep, a_xy, b_xy, p)
    tier_memo = {}
    scales = [p.gen_relief_sigma_m * f for f in (0.5, 1.0, 1.5)]
    # every preset at three relief scales with the normal lake setback, plus every preset with a doubled setback (more room to curve round a lake)
    variants = [(sg, 1.0) for sg in scales] + ([(scales[1], 2.0)] if np.isfinite(L0["lake_dist"]).any() else [])
    if quick:                                                    # a long route is refined in segments: one relief scale only
        variants = [(scales[1], 1.0)]
    out, total, n = [], len(variants) * len(PRESETS), 0
    for sigma, setback in variants:
        L = dict(L0)
        L["tunnel"], L["viaduct"] = relief_layers(L0["z"], sigma, p, r, res)
        L["lake"] = L0["lake_dist"] < p.gen_lake_setback_m * setback
        L["setback_m"] = p.gen_lake_setback_m * setback
        if setback not in tier_memo:
            say(f0, "Finding the lightest kinds of ground that join A and B")
            tier_memo[setback] = _lowest_tier(L, p, prep["corridor"], a_xy, b_xy)
        L["tier_w"] = tier_memo[setback]
        for preset in PRESETS:
            if cancelled():
                raise Cancelled()
            n += 1
            say(f0 + (f1 - f0) * n / total, f"Finding candidate routes ({n}/{total})")
            try:
                rt = (_route_gpu if prep.get("engine") == "gpu" else _route)(prep, L, a_xy, b_xy, p, preset)
            except NoRoute:
                if setback != 1.0 or L is not None and out:      # a variant with more lake room can be cut off while the normal one is not: skip it
                    continue
                raise
            rt.update(preset=preset[0], sigma=sigma, L=L)
            if not any(_same_route(rt["line_m"], o["line_m"]) for o in out):
                out.append(rt)
    if not out:
        raise NoRoute("no route exists between A and B inside the corridor")
    return out


def _score(conn, prep, cands, p, r, say, cancelled, f0, f1):
    """Exact score of every candidate (the real gradient, tunnels, bridges, water and rules)."""
    dem, water = prep["dem"], prep["water_obj"]
    for i, c in enumerate(cands):
        if cancelled():
            raise Cancelled()
        say(f0 + (f1 - f0) * i / max(1, len(cands)), f"Scoring candidate {i + 1}/{len(cands)} with the exact rules")
        try:
            lw = project(c["line_m"], dem.crs, "EPSG:4326")
            feats = repo.load_features(conn, lw, dem.crs)
            c["score"] = evaluate_line(c["preset"], c["line_m"], dem, feats, p, r, water, prep["buildings"])
            for _ in range(2):                              # bridges and ROBs on a straight, 50 m clear either side: repair what the optimiser missed
                sc = c["score"]
                if not any(v["kind"] == "curve_on_structure" for v in sc.violations):
                    break
                co2 = _clear_structures(np.asarray(c["line_m"].coords), sc.structure_spans, p, lambda c_: _hits_blocked(c_, prep))
                ln2 = LineString(co2)
                if len(co2) == len(c["line_m"].coords) and np.allclose(co2, np.asarray(c["line_m"].coords)):
                    break
                lw2 = project(ln2, dem.crs, "EPSG:4326")
                sc2 = evaluate_line(c["preset"], ln2, dem, repo.load_features(conn, lw2, dem.crs), p, r, water, prep["buildings"])
                n1 = sum(v["kind"] == "curve_on_structure" for v in sc.violations)
                n2 = sum(v["kind"] == "curve_on_structure" for v in sc2.violations)
                if n2 < n1 and len(sc2.violations) <= len(sc.violations):
                    c["line_m"], c["score"] = ln2, sc2
                else:
                    break
        except Exception:                                   # a candidate that cannot be scored is not offered
            c["score"] = None
    return [c for c in cands if c["score"] is not None]


def _facts(sc, r, p):
    """Real quantities of a scored candidate, in metres or counts (the criteria of the multi-criteria score, and more)."""
    tunnel = sum(s["length_m"] for s in sc.structures if s["type"] == "tunnel")
    viaduct = sum(s["length_m"] for s in sc.structures if s["type"] == "viaduct")
    bridge = sc.cost.get("major_bridge", 0.0) / max(1e-9, r.major_bridge_per_m * p.track_factor)      # metres of major bridge span
    caution = sum(c["to"] - c["from"] for c in sc.cautions)
    curve_m = sum((getattr(f, "curve_length", None) or 0.0) for f in sc.curves)
    forest = (sum(c["to"] - c["from"] for c in sc.cautions if "forest" in str(c.get("layer_key", "")).lower())
              + sum(v["to"] - v["from"] for v in sc.violations if v["kind"] == "nogo" and "forest" in str(v.get("detail", "")).lower()))
    return {"tunnel_m": tunnel, "viaduct_m": viaduct, "bridge_m": bridge, "caution_m": caution,
            "length_km": sc.length_m / 1000.0, "curve_m": curve_m, "tv_m": tunnel + viaduct, "forest_m": forest,
            "rob": sum(1 for c in sc.crossings if c["kind"] == "road" and str(c.get("note", "")).startswith("ROB")),
            "houses": sc.houses, "towers": sum(1 for c in sc.crossings if c["kind"] == "ht")}


# The multi-criteria score: criterion -> parameter holding its weight (S. No. 1-8 of the criteria sheet; they sum to 100%).
# RFO (rail fly-over) is read here as ROB: no railway layer is mapped, and the ROBs are the grade separations the line needs.
MCA_CRITERIA = (("length_km", "mca_w_length", "Route length (km)"), ("curve_m", "mca_w_curve", "Total curve length (m)"),
                ("bridge_m", "mca_w_bridge", "Major / important bridge length (m)"), ("tv_m", "mca_w_tunnel", "Tunnel + viaduct length (m)"),
                ("rob", "mca_w_rob", "ROBs / flyovers (no.)"), ("forest_m", "mca_w_forest", "Length of forest covered (m)"),
                ("houses", "mca_w_houses", "Habitation infringement (no. of houses)"), ("towers", "mca_w_towers", "Power towers affected (no.)"))


def mca_scores(cands, p):
    """Weighted multi-criteria score of every candidate, 0-100 (higher is better). Each criterion is scaled across the candidates: the lowest
    value scores 1, the highest 0 (all equal: 1), and the scaled values are weighted. Also sets c['cost_score'] (same scaling of the exact cost)
    and c['fit'] = mca_class_share x score + (1 - share) x cost score (the 80 / 20 blend of option 1)."""
    ws = [float(getattr(p, k)) for _, k, _ in MCA_CRITERIA]
    tot = sum(ws) or 1.0

    def scaled(vals):
        lo, hi = min(vals), max(vals)
        return [1.0 if hi <= lo else 1.0 - (v - lo) / (hi - lo) for v in vals]

    parts = {key: scaled([c["facts"][key] for c in cands]) for key, _, _ in MCA_CRITERIA}
    cost = scaled([c["score"].total_cr for c in cands])
    share = float(p.mca_class_share)
    for i, c in enumerate(cands):
        c["mca_parts"] = {key: round(parts[key][i], 3) for key, _, _ in MCA_CRITERIA}
        c["mca"] = 100.0 * sum(w * parts[key][i] for w, (key, _, _) in zip(ws, MCA_CRITERIA)) / tot
        c["cost_score"] = cost[i]
        c["fit"] = share * c["mca"] / 100.0 + (1.0 - share) * cost[i]
    return cands


def pick_alternatives(cands, p, n_alt=3):
    """The alternatives offered, three of different kinds rather than the three cheapest:
      a) best fit: the highest blend of the weighted criteria (80%) and cost (20%)
      b) flat lands: no tunnel (or the least), then the least tunnel + viaduct, then the better weighted score
      c) balanced: between the two, scored on half of (a)'s blend and half of how little tunnel and viaduct it has
    A line with a curve below the minimum radius is only used when there are not enough clean ones. Each gets c['option_kind']."""
    mca_scores(cands, p)
    defective = lambda c: any(v["kind"] == "radius" for v in c["score"].violations)
    pool = [c for c in cands if not defective(c)]
    if len(pool) < min(n_alt, len(cands)):
        pool += sorted((c for c in cands if defective(c)), key=lambda c: -c["fit"])[: min(n_alt, len(cands)) - len(pool)]
    picks = []
    a = max(pool, key=lambda c: (c["fit"], -c["score"].total_cr))
    a["option_kind"] = "best fit"
    picks.append(a)
    rest = [c for c in pool if c is not a]
    if rest and n_alt > 1:
        b = min(rest, key=lambda c: (c["facts"]["tunnel_m"] > 100.0, round(c["facts"]["tunnel_m"] / 100.0), round(c["facts"]["tv_m"] / 200.0), -c["mca"]))
        b["option_kind"] = "flat lands, no tunnels"
        picks.append(b)
        rest = [c for c in rest if c is not b]
    if rest and n_alt > 2:
        tv = [c["facts"]["tv_m"] for c in pool]
        span = (max(tv) - min(tv)) or 1.0
        c_ = max(rest, key=lambda c: (0.5 * c["fit"] + 0.5 * (1.0 - (c["facts"]["tv_m"] - min(tv)) / span), -c["score"].total_cr))
        c_["option_kind"] = "balanced"
        picks.append(c_)
    return picks


def constructability(sc, f):
    """How hard the line is to build, as a tuple compared lexicographically (smaller is easier). Terrain difficulty is already part of it:
    steep or high ground shows up as tunnel, viaduct and structures.
      1. rule violations  2. town / city passed through (m)  3. tunnel + viaduct + water crossed (m, to 100 m)
      4. crossings of roads, power lines, streams and rivers  5. curves  6. protected / sensitive ground crossed (m)"""
    n_cross = sum(1 for c in sc.crossings if c["cost_cr"] > 0)
    return (len(sc.violations), round(sc.urban_m / 100.0), round((f["tunnel_m"] + f["viaduct_m"] + f["bridge_m"]) / 100.0), n_cross, len(sc.curves), round(f["caution_m"]))


def order_alternatives(cands, n_alt, band_pct):
    """The same rule for every alternative: money first, constructability second.
    The candidates are grouped into cost bands (a band = everything within band_pct % of the cheapest line left). One option is offered per
    band, the most constructible line of that band, so option 1 is the best and every next option costs a little more, rising gradually.
    A line with a geometric defect (a curve sharper than the minimum radius: the raster path squeezed between barriers) is not a design:
    clean lines are offered first, defective ones only fill the slots that clean ones cannot. The result is in cost order."""
    def pick(pool, want, taken):
        by_cost = sorted(pool, key=lambda c: c["score"].total_cr)
        remaining, out = list(by_cost), []
        while remaining and len(out) < want:
            cheapest = remaining[0]["score"].total_cr
            band = [c for c in remaining if c["score"].total_cr <= cheapest * (1.0 + band_pct / 100.0)]
            out.append(min(band, key=lambda c: (constructability(c["score"], c["facts"]), c["score"].total_cr)))
            remaining = [c for c in remaining if c not in band]               # the next option is genuinely dearer
        for c in by_cost:                                                     # fewer bands than options: next cheapest left over
            if len(out) >= want:
                break
            if c not in out:
                out.append(c)
        return out

    defective = lambda c: any(v["kind"] == "radius" for v in c["score"].violations)
    clean = [c for c in cands if not defective(c)]
    picks = pick(clean, n_alt, set())
    if len(picks) < n_alt:
        picks += pick([c for c in cands if defective(c)], n_alt - len(picks), set())
    return sorted(picks, key=lambda c: c["score"].total_cr)


def _length_km(line_wgs):
    c = line_wgs.centroid
    return project(line_wgs, "EPSG:4326", utm_epsg(c.x, c.y)).length / 1000.0


def _split_route(line_wgs, seg_km):
    """Where to cut a long coarse route into segments of about seg_km: near each target chainage, at the point (within 15% of a segment) where the
    route is straightest over +/-3 km, so the two halves meet on a straight stretch. Returns (chainages incl. 0 and the length, the route in
    metres, its CRS)."""
    c = line_wgs.centroid
    crs = utm_epsg(c.x, c.y)
    lm = project(line_wgs, "EPSG:4326", crs)
    L = lm.length
    n = max(1, int(round(L / (seg_km * 1000.0))))
    seg = L / n
    joints = [0.0]
    for i in range(1, n):
        tgt, best = i * seg, None
        for off in np.arange(-0.15 * seg, 0.15 * seg + 1.0, 1000.0):
            d = tgt + off
            q0, q1, q2 = (np.array(lm.interpolate(x).coords[0]) for x in (max(0.0, d - 3000.0), d, min(L, d + 3000.0)))
            v1, v2 = q1 - q0, q2 - q1
            ang = abs(math.atan2(v1[0] * v2[1] - v1[1] * v2[0], float(v1 @ v2)))
            if best is None or ang < best[0]:
                best = (ang, d)
        joints.append(best[1])
    joints.append(L)
    return joints, lm, crs


def _segmented_candidates(conn, routes, a_lonlat, b_lonlat, p, r, dem_source, cache_dir, dem_provider, say, cancelled, f0, f1):
    """The detailed search of a LONG route, in batches. One band round a route hundreds of km long would not fit the device at full detail, and
    nothing needs it to: the coarse route already says where the line goes. The first gen_families coarse routes (cheapest first) are each cut
    into segments of about gen_segment_km at straight stretches; every segment gets its own band, grid and search (A and B of a segment are the
    cut points), one after the other, so memory is that of one segment. Candidate k of a family joins the k-th cheapest candidate of every
    segment (the first family gets gen_variants_long candidates, the others one). The joined lines are checked together on a 30 m corridor:
    curves that do not fit at a cut are repaired there, and the exact scoring that follows judges the whole line. Returns the same as
    _band_candidates (the prep is the 30 m scoring corridor)."""
    fams = []                                                    # the cheapest coarse routes that really differ: bands round routes closer than a band merge
    for rt in routes:                                            # (routes are in WGS84: compare in metres)
        c_ = rt.centroid
        crs_ = utm_epsg(c_.x, c_.y)
        if not any(_same_route(project(rt, "EPSG:4326", crs_), project(o, "EPSG:4326", crs_), tol_m=float(p.gen_band_km) * 1000.0) for o in fams):
            fams.append(rt)
        if len(fams) >= max(1, int(p.gen_families)):
            break
    seg_km = float(p.gen_segment_km)
    plan = [_split_route(f, seg_km) for f in fams]
    total = sum(len(j) - 1 for j, _, _ in plan)
    done, stitched, res_min = 0, [], 1e9
    for fi, (joints, lm, crs) in enumerate(plan):
        n = len(joints) - 1
        segs = []
        for si in range(n):
            if cancelled():
                raise Cancelled()
            sub = project(substring(lm, joints[si], joints[si + 1]), crs, "EPSG:4326")
            a_ll = tuple(a_lonlat) if si == 0 else sub.coords[0]
            b_ll = tuple(b_lonlat) if si == n - 1 else sub.coords[-1]
            lo = f0 + (f1 - f0) * done / total
            hi = f0 + (f1 - f0) * (done + 1) / total
            say(lo, f"Route {fi + 1}/{len(plan)}, segment {si + 1}/{n} ({(joints[si + 1] - joints[si]) / 1000.0:.0f} km): detailed search")
            cands, _, prep = _band_candidates(conn, sub, a_ll, b_ll, p, r, dem_source, cache_dir, dem_provider, "gpu", say, cancelled, lo, hi, quick=len(fams) > 1)
            cr, res_min = prep["dem"].crs, min(res_min, prep["res"])
            lst = []
            for c in sorted(cands, key=lambda c: (c["bad"], c["proxy"])):          # fewest misfitting curves first, then cheapest
                c2 = {k: v for k, v in c.items() if k not in ("L", "line_m")}
                c2["wgs"] = project(c["line_m"], cr, "EPSG:4326")
                lst.append(c2)
            segs.append(lst)
            done += 1
            del prep, cands
            if HAVE_GPU and torch.cuda.is_available():
                torch.cuda.empty_cache()
        for k in range(max(1, int(p.gen_variants_long)) if fi == 0 else 1):
            parts = [lst[min(k, len(lst) - 1)] for lst in segs]
            coords = []
            for part in parts:
                cs = list(part["wgs"].coords)
                coords += cs if not coords else cs[1:]
            stitched.append({"wgs": LineString(coords), "proxy": sum(x["proxy"] for x in parts), "preset": parts[0]["preset"], "sigma": parts[0]["sigma"],
                             "tol": 0, "bad": sum(x["bad"] for x in parts), "bad_segments": sum(x["bad"] for x in parts), "lake_km": round(sum(x["lake_km"] for x in parts), 1),
                             "tier_w": max((x.get("tier_w") or 1.0) for x in parts), "ips_mode": ",".join(sorted({x.get("ips_mode") or "" for x in parts})),
                             "ips_why": "", "grid_m": res_min, "segments": n})
    c0 = stitched[0]["wgs"].centroid
    crs0 = utm_epsg(c0.x, c0.y)                                  # distances are compared in metres, not degrees
    uniq = []
    for c in stitched:
        if not any(_same_route(project(c["wgs"], "EPSG:4326", crs0), project(o["wgs"], "EPSG:4326", crs0)) for o in uniq):
            uniq.append(c)
    say(f1, "Joining the segments and checking the whole line")
    prep = _prepare(conn, MultiLineString([list(c["wgs"].coords) for c in uniq]), 1.0, p, r, dem_source, cache_dir, dem_provider, res=30.0, max_cells=60_000_000)
    prep["engine"] = "gpu"
    crs = prep["dem"].crs
    for c in uniq:
        co = np.asarray(project(c["wgs"], "EPSG:4326", crs).coords)
        c["bad_stitched"] = sum(not f.ok for f in fit_curves(co, p)) if len(co) > 2 else 0
        co, nb = _repair_curves(co, p, lambda c_: _hits_blocked(c_, prep))
        c["line_m"], c["bad"] = LineString(co), nb
        c.pop("wgs", None)
    return uniq, float(p.gen_band_km), prep


def _band_candidates(conn, area_line, a_lonlat, b_lonlat, p, r, dem_source, cache_dir, dem_provider, engine, say, cancelled, f0, f1, quick=False):
    """The detailed search: full detail, but only in a band round `area_line` (one or several coarse routes). The band widens if it holds no
    route, and (GPU engine) is redone on a coarser grid if the device runs out of memory. Returns (candidates, band half-width used, prep)."""
    area_line_ = area_line
    bands = [float(p.gen_band_km)]
    while bands[-1] < 4.0 * p.gen_band_km:
        bands.append(round(bands[-1] * 1.6, 1))
    cands, used, prep = None, bands[0], None
    cell_scale = 1.0                                             # shrinks if the device runs out of memory: the same band on a coarser grid
    fs = lambda i: f0 + (f1 - f0) * 0.1 * i
    for i, w in enumerate(bands):
        if cancelled():
            raise Cancelled()
        say(fs(i), f"Preparing terrain, land use and constraints in a ±{w:g} km band round the best route" + (" (band widened)" if i else ""))
        if engine == "gpu":                                      # full detail (10 m by default) in the band, as much as the device holds
            prep = _prepare(conn, area_line_, w, p, r, dem_source, cache_dir, dem_provider, res=float(p.gen_fine_res_m), max_cells=int(gdevice.cell_budget(p.gen_max_cells_m * 1e6) * cell_scale))
        else:
            prep = _prepare(conn, area_line_, w, p, r, dem_source, cache_dir, dem_provider)
        prep["engine"] = engine
        add_building_layers(prep, a_lonlat, b_lonlat, p, r)
        a_xy = project(Point(a_lonlat), "EPSG:4326", prep["dem"].crs).coords[0]
        b_xy = project(Point(b_lonlat), "EPSG:4326", prep["dem"].crs).coords[0]
        try:
            for attempt in range(4):
                try:
                    cands, used = _candidates(prep, a_xy, b_xy, p, r, say, cancelled, f0 + (f1 - f0) * 0.3, f1, quick), w
                    break
                except torch.OutOfMemoryError if HAVE_GPU else () :
                    if attempt == 3:
                        raise
                    torch.cuda.empty_cache()
                    cell_scale *= 0.55
                    say(fs(i), f"Out of device memory: the ±{w:g} km band is redone on a coarser grid")
                    prep = None
                    prep = _prepare(conn, area_line_, w, p, r, dem_source, cache_dir, dem_provider, res=float(p.gen_fine_res_m),
                                    max_cells=int(gdevice.cell_budget(p.gen_max_cells_m * 1e6) * cell_scale))
                    prep["engine"] = engine
                    add_building_layers(prep, a_lonlat, b_lonlat, p, r)
                    a_xy = project(Point(a_lonlat), "EPSG:4326", prep["dem"].crs).coords[0]
                    b_xy = project(Point(b_lonlat), "EPSG:4326", prep["dem"].crs).coords[0]
            break
        except NoRoute:
            say(fs(i), f"The band of ±{w:g} km is blocked; widening")
    if cands is None:
        raise ValueError(f"No route could be found round the coarse route even in a band of ±{bands[-1]:g} km. A lake, reservoir or no-go area is in the way: "
                         f"Lakes and reservoirs are always gone around, never bridged: move A or B.")
    return cands, used, prep



def generate(conn, a_lonlat, b_lonlat, *, corridor_km=5.0, n_alt=3, dem_source="copernicus", cache_dir: Path,
             overrides=None, progress=None, cancelled=lambda: False, dem_provider=None, engine=None, profile=None) -> list[dict]:
    """Candidate alignments from A to B. profile: a learned weight profile (default $MCA_PROFILE, else the database weights); its name is stored in each option's meta.
      1. The corridor starts at +/- corridor_km around the straight line. Open water (reservoirs, lakes) and no-go areas are avoided; if they
         leave no route, the corridor is widened (x1.6 each time, up to gen_corridor_max_km) until one exists.
      2. A pool of different routes is found (every preset, at three ground-relief scales).
      3. Each is scored with the exact engine (real gradient, tunnels, bridges, water, rules). The alternatives follow ONE rule: money first
         (cheapest is option 1, each next a little dearer), constructability second (within a cost band: fewest rule violations, least
         tunnel / viaduct / water, fewest crossings, fewest curves).
    Lakes and reservoirs are never crossed: if even the widest corridor is blocked, generation stops with an explanation."""
    say = progress or (lambda f, m: None)
    straight = LineString([a_lonlat, b_lonlat])
    if math.hypot((a_lonlat[0] - b_lonlat[0]) * math.cos(math.radians(a_lonlat[1])), a_lonlat[1] - b_lonlat[1]) * 111.0 > MAX_KM:
        raise ValueError(f"A and B are more than {MAX_KM:g} km apart")
    profile = repo.active_profile(profile)
    p, r = repo.load_params(conn, profile=profile, **(overrides or {})), repo.load_rates(conn)
    engine = engine or os.environ.get("MCA_ENGINE") or ("gpu" if HAVE_GPU and torch.cuda.is_available() else "classic")
    if engine == "gpu" and not HAVE_GPU:
        engine = "classic"
    routes, levels, coarse_w, coarse_tier = _coarse_search(conn, a_lonlat, b_lonlat, straight, corridor_km, p, r, dem_source, cache_dir, dem_provider,
                                                           say, cancelled, 0.02, 0.20, engine)
    if routes is None:                                          # lakes are never crossed, so there is nothing to offer
        widest = max((lv["half_width_km"] for lv in levels), default=corridor_km)
        raise ValueError(f"A lake, reservoir or no-go area blocks every route between A and B (searched to ±{widest:g} km of the straight line). "
                         f"Lakes and reservoirs are always gone around, never bridged: move A or B.")
    area_line = routes[0] if len(routes) == 1 else MultiLineString([list(l.coords) for l in routes])
    if engine == "gpu" and max(_length_km(l) for l in routes) > 1.5 * float(p.gen_segment_km):
        cands, used, prep = _segmented_candidates(conn, routes, a_lonlat, b_lonlat, p, r, dem_source, cache_dir, dem_provider, say, cancelled, 0.22, 0.55)
    else:
        cands, used, prep = _band_candidates(conn, area_line, a_lonlat, b_lonlat, p, r, dem_source, cache_dir, dem_provider, engine, say, cancelled, 0.22, 0.55)
    scored = _score(conn, prep, cands, p, r, say, cancelled, 0.55, 0.95) if p.gen_score_candidates else []
    for c in scored:
        c["facts"] = _facts(c["score"], r, p)
    if scored:
        picks = pick_alternatives(scored, p, n_alt)
    else:                                                       # scoring switched off: the proxy order (cheapest first)
        picks = sorted(cands, key=lambda c: c["proxy"])[:n_alt]
    out, stamp = [], time.strftime("%H:%M")
    for k, c in enumerate(picks):
        name = f"Option {k + 1}{' - ' + c['option_kind'] if c.get('option_kind') else ''} ({stamp})"
        sc, f = c.get("score"), c.get("facts")
        extra_meta = ({"option_kind": c.get("option_kind"), "mca_score": round(c["mca"], 1), "mca_parts": c["mca_parts"], "fit_score": round(c["fit"], 3),
                       "criteria": {k_: round(float(f[k_]), 2) for k_, _, _ in MCA_CRITERIA}} if "mca" in c else {})
        meta = {"option": k + 1, "weights_profile": profile or "database", "variant": c["preset"], "proxy_cost_cr": round(c["proxy"], 1), "simplify_tol_m": c["tol"], "curves_not_fitting": c["bad"], "grid_m": prep["res"],
                "a": list(a_lonlat), "b": list(b_lonlat), "corridor_km": float(corridor_km), "corridor_used_km": coarse_w, "widened": coarse_w > float(corridor_km), "band_km": used, "engine": engine, "grid_m": round(c.get("grid_m") or prep["res"], 1), "segments": c.get("segments", 1), "misfits_before_joining": c.get("bad_segments"), "misfits_after_joining": c.get("bad_stitched"), "misfits_after_repair": c["bad"], "ips_mode": c.get("ips_mode"), "ips_why": c.get("ips_why"),
                "search_levels": levels, "gateways": next((lv.get("gateways") for lv in levels if lv.get("chosen")), None),
                "lake_km_crossed": c["lake_km"], "water_mask": prep["water"], "relief_scale_m": c["sigma"],
                "heaviest_ground": tier_name(c.get("tier_w"), p), "ground_tier_weight": None if c.get("tier_w") is None or not np.isfinite(c["tier_w"]) else float(c["tier_w"]),
                "candidates_found": len(cands), "candidates_scored": len(scored)}
        if sc is not None:
            meta.update(exact_cost_cr=round(sc.total_cr, 1), tunnel_km=round(f["tunnel_m"] / 1000, 2), viaduct_km=round(f["viaduct_m"] / 1000, 2),
                        water_km=round(f["bridge_m"] / 1000, 2), caution_km=round(f["caution_m"] / 1000, 2), rule_violations=len(sc.violations),
                        curves=len(sc.curves), crossings=sum(1 for x in sc.crossings if x["cost_cr"] > 0), cost_band_pct=p.gen_cost_band_pct,
                        houses=sc.houses, rr_cr=round(sc.cost.get("rr", 0.0), 1), urban_km=round(sc.urban_m / 1000.0, 2),
                        curve_on_structure_detail=[v["detail"] for v in sc.violations if v["kind"] == "curve_on_structure"][:8],
                        rule_violation_kinds={k: sum(1 for v in sc.violations if v["kind"] == k) for k in sorted({v["kind"] for v in sc.violations})})
        meta.update(extra_meta)
        out.append({"name": name, "line": project(c["line_m"], prep["dem"].crs, "EPSG:4326"), "meta": meta})
    say(1.0, "Done")
    return out
