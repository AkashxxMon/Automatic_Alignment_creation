"""Training windows (Step 1 of ml_from_landxml.md).

A window is a ~50 km stretch of a human route. A and B are the route's points at its ends. The corridor is a band round the STRAIGHT line A-B,
wide enough to hold the human route plus a margin, so the corridor does not trace the answer. The cost layers are made with the generator's own
functions (_prepare, add_building_layers, add_class_tiers, _lowest_tier) and the database parameters, so a weight learned on them means the
same in the generator. One window = one compressed .npz (layers, human path) + one .json (metadata, Step 2 baseline).
"""
from __future__ import annotations
import csv
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from affine import Affine
from pyproj import Transformer
from shapely.geometry import LineString

STORE_KEYS = ("slope", "caution", "road", "ht", "stream", "water", "tunnel", "viaduct", "river_near", "houses", "urban", "lulc", "cls_w",
              "lake", "nogo", "lake_dist", "river", "z", "wm")


@dataclass
class Window:
    wid: str
    route: str
    ch: np.ndarray
    lon: np.ndarray
    lat: np.ndarray
    level: np.ndarray
    epsg: np.ndarray

    @property
    def a(self):
        return float(self.lon[0]), float(self.lat[0])

    @property
    def b(self):
        return float(self.lon[-1]), float(self.lat[-1])


def read_samples(path: Path) -> dict[str, dict[str, np.ndarray]]:
    cols = defaultdict(lambda: defaultdict(list))
    with open(path) as f:
        for row in csv.DictReader(f):
            c = cols[row["route"]]
            c["ch"].append(float(row["chainage_m"]))
            c["lon"].append(float(row["lon"]))
            c["lat"].append(float(row["lat"]))
            c["epsg"].append(int(row["epsg"]))
            c["level"].append(float(row["design_level_m"]) if row["design_level_m"] else np.nan)
    return {r: {k: np.asarray(v) for k, v in c.items()} for r, c in cols.items()}


def cut_windows(samples: dict, length_km: float = 50.0, min_km: float = 20.0) -> list[Window]:
    """Consecutive windows of about length_km along each route (the last one absorbs a short remainder). A gap in chainage ends a window."""
    out = []
    for route, s in sorted(samples.items()):
        ch = s["ch"]
        brk = np.flatnonzero(np.diff(ch) > 1.5 * np.median(np.diff(ch))) + 1
        for i0, i1 in zip(np.r_[0, brk], np.r_[brk, len(ch)]):
            n = len(ch[i0:i1])
            span = ch[i1 - 1] - ch[i0]
            k = max(1, int(round(span / (length_km * 1000.0))))
            edges = np.linspace(i0, i1 - 1, k + 1).round().astype(int)
            for j in range(k):
                a, b = edges[j], edges[j + 1]
                if (ch[b] - ch[a]) < min_km * 1000.0:
                    continue
                sl = slice(a, b + 1)
                out.append(Window(f"{route}_{int(ch[a] // 1000):05d}", route, ch[sl], s["lon"][sl], s["lat"][sl], s["level"][sl], s["epsg"][sl]))
    return out


def cells_of_line(xy: np.ndarray, tf: Affine, shape) -> np.ndarray:
    """The grid cells (row, col) a polyline passes through, in order, 8-connected, without repeats in a row."""
    seg = np.hypot(*np.diff(xy, axis=0).T)
    res = abs(tf.a)
    pts = [xy[:1]]
    for p0, p1, L in zip(xy[:-1], xy[1:], seg):
        n = max(1, int(math.ceil(L / (res / 4.0))))
        t = np.linspace(0, 1, n + 1)[1:, None]
        pts.append(p0 + t * (p1 - p0))
    P = np.concatenate(pts)
    inv = ~tf
    col = np.floor((P[:, 0] - tf.c) / tf.a).astype(int)
    row = np.floor((P[:, 1] - tf.f) / tf.e).astype(int)
    rc = np.stack([row, col], 1)
    keep = np.r_[True, np.any(np.diff(rc, axis=0) != 0, axis=1)]
    rc = rc[keep]
    ok = (rc[:, 0] >= 0) & (rc[:, 1] >= 0) & (rc[:, 0] < shape[0]) & (rc[:, 1] < shape[1])
    return rc[ok]


def prepare_window(conn, w: Window, p, r, cache_dir: Path, out_dir: Path, margin_km: float = 3.0, min_half_km: float = 4.0,
                   max_half_km: float = 15.0, res: float = 30.0) -> dict:
    """Build and save one window. Returns its metadata (also written to <wid>.json)."""
    from ingest.readers.geojson import project
    from mca_engine import generate as G
    from mca_engine.evaluate import evaluate_line
    from mca_db import repository as repo

    straight = LineString([w.a, w.b])
    # deviation of the human route from the straight line, in metres (local UTM of the window's first sample)
    crs0 = f"EPSG:{int(w.epsg[0])}"
    t0 = Transformer.from_crs("EPSG:4326", crs0, always_xy=True)
    hx, hy = t0.transform(w.lon, w.lat)
    st = LineString([(hx[0], hy[0]), (hx[-1], hy[-1])])
    dev_km = max(st.distance(__import__("shapely").geometry.Point(x, y)) for x, y in zip(hx[::10], hy[::10])) / 1000.0
    half = max(min_half_km, dev_km + margin_km)
    meta = {"wid": w.wid, "route": w.route, "ch_from": float(w.ch[0]), "ch_to": float(w.ch[-1]), "a": w.a, "b": w.b,
            "deviation_km": round(dev_km, 2), "half_width_km": round(half, 2)}
    if half > max_half_km:
        meta["skipped"] = f"human route strays {dev_km:.1f} km from the straight line A-B (corridor would exceed +/-{max_half_km:g} km)"
        return meta

    prep = G._prepare(conn, straight, half, p, r, "copernicus", cache_dir, None, res=res, max_cells=12_000_000)
    G.add_building_layers(prep, w.a, w.b, p, r)
    dem = prep["dem"]
    to_m = Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True)
    a_xy, b_xy = to_m.transform(*w.a), to_m.transform(*w.b)
    G.add_class_tiers(prep, a_xy, b_xy, p)
    L = prep["L"]
    tier = G._lowest_tier(L, p, prep["corridor"], a_xy, b_xy)
    hxm, hym = to_m.transform(w.lon, w.lat)
    hxy = np.stack([hxm, hym], 1)
    hrc = cells_of_line(hxy, L["tf"], L["shape"])
    ground = dem.sample(hxm, hym)

    # what the human path runs through that the generator treats as impassable
    c0 = G.cost_array(L, p, corridor=prep["corridor"], apply_tier=False)
    idx = tuple(hrc.T)
    blocked = {"outside_corridor": int((~prep["corridor"][idx]).sum()), "nogo": int(L["nogo"][idx].sum()), "lake": int(L["lake"][idx].sum()),
               "above_tier": int((L["cls_w"][idx] > tier).sum()) if np.isfinite(tier) else 0,
               "cells": int(len(hrc)), "impassable_any": int((~np.isfinite(c0[idx])).sum())}

    # Step 2 baseline: the exact engine on the human route (its own grade line; design level from LandXML kept alongside)
    line_m = LineString(hxy)
    try:
        feats = repo.load_features(conn, project(line_m, dem.crs, "EPSG:4326"), dem.crs)
        sc = evaluate_line(w.wid, line_m, dem, feats, p, r, prep["water_obj"], prep["buildings"])
        base = {"total_cr": sc.total_cr, "length_m": sc.length_m, "compliant": sc.compliant, "cost": sc.cost,
                "violations": [{k: v[k] for k in ("kind", "from", "to", "detail") if k in v} for v in sc.violations],
                "violation_kinds": {k: sum(1 for v in sc.violations if v["kind"] == k) for k in sorted({v["kind"] for v in sc.violations})},
                "structures": sc.structures, "houses": sc.houses, "urban_m": sc.urban_m, "curves": len(sc.curves)}
    except Exception as e:                                         # the baseline is a report: a failure is recorded, not fatal
        base = {"error": f"{type(e).__name__}: {e}"}

    arrays = {k: np.asarray(L[k]).astype(bool if np.asarray(L[k]).dtype == bool else "float32") for k in STORE_KEYS if k in L}
    tmp = out_dir / f"{w.wid}.tmp.npz"                         # written under a temporary name, renamed when complete
    np.savez_compressed(tmp, corridor=prep["corridor"], human_rc=hrc.astype("int32"), human_xy=hxy,
                        human_ch=w.ch, human_level=w.level, human_ground=ground, **arrays)
    meta.update(crs=dem.crs, res=float(prep["res"]), shape=list(L["shape"]), tf=list(L["tf"])[:6], base=float(L["base"]),
                tier_w=None if not np.isfinite(tier) else float(tier), a_xy=list(a_xy), b_xy=list(b_xy), water_mask=bool(prep["water"]),
                human_blocked=blocked, baseline=base)
    json.dump(meta, open(out_dir / f"{w.wid}.json", "w"), indent=1, default=float)
    tmp.replace(out_dir / f"{w.wid}.npz")
    return meta


def window_files(win_dir: Path) -> list[Path]:
    """Complete windows only (an .npz with its .json; temporary files of a window being written are left out)."""
    return [f for f in sorted(Path(win_dir).glob("*.npz")) if not f.name.endswith(".tmp.npz") and f.with_suffix(".json").exists()]


def load_window(path_npz: Path) -> tuple[dict, dict]:
    meta = json.load(open(path_npz.with_suffix(".json")))
    z = np.load(path_npz)
    return meta, {k: z[k] for k in z.files}
