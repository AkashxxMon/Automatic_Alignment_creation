"""Run the Mode-1 scorer on a set of alignments and store the result (shared by the API and scripts).

Steps: corridor DEM + water mask (downloaded once, cached) -> per alignment: features from the database, score ->
rank -> save to mca.* -> JSON-ready payload.
"""
from __future__ import annotations
import dataclasses
import hashlib
import math
import os
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, mapping
from shapely.ops import substring

from ingest.readers.dem_fetch import build_dem, build_water
from ingest.readers.geojson import project
from mca_db import repository as repo
from mca_engine.compare import rank_lines
from mca_engine.evaluate import evaluate_line
from mca_engine.raster.dem import GridDEM
from mca_engine.raster.water import WaterMask


class Cancelled(Exception):
    pass


def corridor_bbox(lines_wgs, buffer_km: float):
    b = [l.bounds for l in lines_wgs]
    w, s, e, n = min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)
    lat = (s + n) / 2
    dlat, dlon = buffer_km / 111.0, buffer_km / (111.0 * math.cos(math.radians(lat)))
    return (w - dlon, s - dlat, e + dlon, n + dlat)


def ensure_dem(bbox, source: str, cache_dir: Path, res: float = 30.0):
    """(dem_path, water_path) for the bbox; cached by the bbox rounded outward to 0.05 deg."""
    r = 0.05
    key = tuple(round(v, 4) for v in (math.floor(bbox[0] / r) * r, math.floor(bbox[1] / r) * r,
                                      math.ceil(bbox[2] / r) * r, math.ceil(bbox[3] / r) * r))
    h = hashlib.sha1(f"{key}|{source}|{res}".encode()).hexdigest()[:12]
    cache_dir.mkdir(parents=True, exist_ok=True)
    dem, water = cache_dir / f"dem_{h}.tif", cache_dir / f"water_{h}.tif"
    if not dem.exists():
        part = dem.with_name(dem.name + ".part")             # a download that is stopped or crashes leaves only a .part file
        build_dem(key, str(part), source, res)
        os.replace(part, dem)
    if not water.exists():
        part = water.with_name(water.name + ".part")
        try:
            build_water(key, str(part))
            os.replace(part, water)
        except Exception:                                    # water mask is optional: assumed class widths are used
            part.unlink(missing_ok=True)
            return dem, None
    return dem, water


def _down(a, n=600):
    a = np.asarray(a, dtype=float)
    if len(a) <= n:
        return [round(float(x), 2) for x in a]
    idx = np.linspace(0, len(a) - 1, n).astype(int)
    return [round(float(a[i]), 2) for i in idx]


def _violation_geometry(line_m: LineString, crs: str, v: dict):
    """Where a violation is on the map: the stretch of the line between its chainages (a point if it has no length)."""
    a, b = float(v["from"]), float(v["to"])
    L = line_m.length
    a, b = max(0.0, min(a, L)), max(0.0, min(b, L))
    g = substring(line_m, a, b) if b - a >= 1.0 else line_m.interpolate(a)
    if g.geom_type == "LineString":
        g = g.simplify(2.0)
    return mapping(project(g, crs, "EPSG:4326"))


ICON_CAP = 400                                              # icons per kind per line


def _geom_at(line_m, crs, a, b=None):
    """GeoJSON of the line at chainage a (a point) or between a and b (a stretch)."""
    L = line_m.length
    if b is None or b - a < 1.0:
        g = line_m.interpolate(max(0.0, min(a, L)))
    else:
        g = substring(line_m, max(0.0, min(a, L)), max(0.0, min(b, L)))
        if g.geom_type == "LineString":
            g = g.simplify(2.0)
    return mapping(project(g, crs, "EPSG:4326"))


def structure_features(r, line_m, crs) -> list[dict]:
    """What is important along the line, as map features: tunnels, viaducts, bridges, road and rail grade separations, power line
    crossings, towns and cities passed through, protected areas. Each has an icon name and a label for the map."""
    out, n = [], {}

    def add(icon, geometry, label, stretch=False):
        n[icon] = n.get(icon, 0) + 1
        if n[icon] <= ICON_CAP:
            out.append({"icon": icon, "geometry": geometry, "label": label, "stretch": stretch})

    for s in r.structures:
        mid = (s["from"] + s["to"]) / 2.0
        if s["type"] == "tunnel":
            add("tunnel", _geom_at(line_m, crs, s["from"], s["to"]), f"Tunnel, {s['length_m']:,.0f} m", True)
            add("tunnel", _geom_at(line_m, crs, s["from"]), f"Tunnel portal ({s['length_m']:,.0f} m tunnel)")
            add("tunnel", _geom_at(line_m, crs, s["to"]), f"Tunnel portal ({s['length_m']:,.0f} m tunnel)")
        else:
            add("viaduct", _geom_at(line_m, crs, s["from"], s["to"]), f"Viaduct, {s['length_m']:,.0f} m", True)
            add("viaduct", _geom_at(line_m, crs, mid), f"Viaduct, {s['length_m']:,.0f} m")
    for c in r.crossings:
        if not c["cost_cr"] and "measured" not in (c["note"] or ""):
            continue
        k, note = c["kind"], c["note"] or ""
        ang = c.get("angle_deg")
        at = f" · crosses at {ang:.0f}° to the line (90° = square, skew {90 - ang:.0f}°)" if ang is not None else ""
        if k == "river_major":
            add("bridge", _geom_at(line_m, crs, c["chainage"]), f"Bridge over a major river ({note}){at}")
        elif k == "stream_minor":
            add("bridge_minor", _geom_at(line_m, crs, c["chainage"]), f"Minor bridge ({note}){at}")
        elif k == "water_body":
            add("bridge", _geom_at(line_m, crs, c["chainage"]), f"Water crossing ({note}): lakes and ponds are to be gone around")
        elif k == "road":
            add("rob" if note.startswith("ROB") else "rub", _geom_at(line_m, crs, c["chainage"]),
                ("Road over rail (ROB)" if note.startswith("ROB") else "Road under rail (RUB)") + f": {note[3:].strip()}{at}")
        elif k == "ht":
            add("power", _geom_at(line_m, crs, c["chainage"]), f"Power line crossing ({note}){at}")
    for c in r.cautions:
        if c["layer_key"] == "urban_area":
            add("town", _geom_at(line_m, crs, c["from"], c["to"]), f"Passes through a town or city for {(c['to'] - c['from']) / 1000:.1f} km", True)
            add("town", _geom_at(line_m, crs, (c["from"] + c["to"]) / 2.0), f"Passes through a town or city for {(c['to'] - c['from']) / 1000:.1f} km")
        elif c.get("priority", 9) <= 2 and c["to"] - c["from"] > 0:
            add("protected", _geom_at(line_m, crs, (c["from"] + c["to"]) / 2.0),
                f"{c['layer_key'].replace(':', ' ').replace('_', ' ')} ({c['name']}), {c['to'] - c['from']:.0f} m")
    return out


def line_detail(r, p, line_m: LineString | None = None, crs: str | None = None) -> dict:
    """Everything the UI needs to show one scored line (stored in mca.line_results.detail)."""
    prof = r.profile
    caut: dict = {}
    for c in r.cautions:
        d = caut.setdefault(c["layer_key"], {"layer_key": c["layer_key"], "count": 0, "length_m": 0.0, "priority": c.get("priority", 5)})
        d["count"] += 1
        d["length_m"] += c["to"] - c["from"]
    ch = np.asarray(prof["chainage"])
    stride = max(1, len(ch) // 600)
    return {
        "length_m": r.length_m, "total_cr": r.total_cr, "compliant": r.compliant, "cost": r.cost,
        "violations": [dict(v, geometry=_violation_geometry(line_m, crs, v)) if line_m is not None and v["kind"] != "dem_gap" and i < 300 else v
                       for i, v in enumerate(r.violations)],
        "warnings": sorted(set(r.warnings)),
        "cautions": sorted(caut.values(), key=lambda d: (d["priority"], d["layer_key"])),
        "structures": r.structures,
        "crossings": [{k: v for k, v in c.items()} for c in r.crossings if c["cost_cr"] or c.get("weight") is not None or "measured" in (c["note"] or "")],
        "curves": [{"chainage": c.chainage_ip, "R": c.R, "deflection": c.deflection_deg, "ok": c.ok, "reason": c.reason} for c in r.curves],
        "vertical": {"route_group": r.vertical["route_group"], "sections": r.vertical["sections"][:400],
                     "vertical_curves": r.vertical["vertical_curves"][:400], "stations": r.vertical["stations"]},
        "profile": {"chainage": _down(ch[::stride]), "ground": _down(np.asarray(prof["ground"])[::stride]),
                    "formation": _down(np.asarray(prof["formation"])[::stride])},
        "social": {"houses": r.houses, "rr_cr": r.cost.get("rr", 0.0), "corridor_width_m": p.corridor_width_m, "urban_km": round(r.urban_m / 1000.0, 2)},
        "features": structure_features(r, line_m, crs) if line_m is not None else [],
        "not_included": list(r.not_included),
    }


def run_alignments(conn, lines_wgs: dict[str, LineString], *, overrides: dict | None = None, dem_source: str = "copernicus",
                   buffer_km: float = 3.0, note: str = "", cache_dir: Path, progress=None, cancelled=lambda: False,
                   dem_provider=None, save: bool = True) -> dict:
    """lines_wgs: {name: LineString lon/lat}. Returns the JSON payload (and saves the run when save=True)."""
    say = progress or (lambda f, m: None)
    p, r = repo.load_params(conn, **(overrides or {})), repo.load_rates(conn)
    say(0.02, "Preparing terrain (DEM + water)")
    bbox = corridor_bbox(list(lines_wgs.values()), buffer_km)
    dem_path, water_path = (dem_provider or ensure_dem)(bbox, dem_source, cache_dir)
    dem = GridDEM.from_geotiff(str(dem_path))
    water = WaterMask.from_geotiff(str(water_path)) if water_path else None
    say(0.06, "Counting houses and finding towns")
    houses = repo.load_building_grid(conn, bbox, p)                       # once per run: houses per 30 m cell for the whole corridor
    results, social, details = [], {}, {}
    names = list(lines_wgs)
    for i, name in enumerate(names):
        if cancelled():
            raise Cancelled()
        say(0.10 + 0.80 * i / len(names), f"Scoring {name} ({i + 1}/{len(names)})")
        lw = lines_wgs[name]
        lm = project(lw, "EPSG:4326", dem.crs)
        feats = repo.load_features(conn, lw, dem.crs)
        res = evaluate_line(name, lm, dem, feats, p, r, water, houses)
        social[name] = (res.houses, None)                                   # houses in the corridor (the footprint area is no longer measured)
        results.append(res)
        details[name] = line_detail(res, p, lm, dem.crs)
    out = rank_lines(results)
    rank = {row["line"]: row["rank"] for row in out["ranked"]}
    by_cost = {r.line_id: i + 1 for i, r in enumerate(sorted(results, key=lambda r: r.total_cr))}   # plain cost order, rule breaks ignored
    for n in names:
        details[n]["cost_rank"] = by_cost[n]
    summary = {"dem_source": dem_source, "water_mask": water_path is not None, "design_speed_kmph": p.design_speed_kmph,
               "ranked": out["ranked"], "non_compliant": [x.line_id for x in out["non_compliant"]]}
    run_id = None
    if save and not cancelled():
        say(0.95, "Saving results")
        run_id = repo.save_run(conn, note, str(dem_path), p, r, lines_wgs, results, out, social, details, summary)
    return {"run_id": run_id, "summary": summary,
            "lines": sorted(({"name": n, "rank": rank.get(n), **details[n]} for n in names),
                            key=lambda l: (l["rank"] is None, l["rank"] or 0, l["total_cr"]))}
