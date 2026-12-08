"""Database access for the MCA tool. Reads osm_india only through the mca.v_* views; writes only to mca.*."""
from __future__ import annotations
import dataclasses
import json
import os
from dataclasses import fields

import numpy as np
import shapely
from shapely.geometry import LineString

from common.config import Params, Rates
from ingest.readers.geojson import project
from mca_engine.features import Feature

_CLIP_DEG = 0.005      # ~500 m: features are clipped to this buffer around the line before transfer
_SRC = "EPSG:4326"


# ---------------------------------------------------------------- configuration
def active_profile(profile: str | None = None) -> str | None:
    """The learned weight profile in use: the one asked for, else $MCA_PROFILE, else None (the database weights in mca.params)."""
    return profile or os.environ.get("MCA_PROFILE") or None


def load_params(conn, profile: str | None = None, **overrides) -> Params:
    """mca.params, then the gen_* weights of a learned profile (mca.params_learned), then explicit overrides (which win).
    profile defaults to $MCA_PROFILE; a profile that does not exist is an error, never a silent fall back to the database weights."""
    d = {k: v for k, v in conn.execute("SELECT key, value FROM mca.params")}
    profile = active_profile(profile)
    if profile:
        learned = {k: v for k, v in conn.execute("SELECT key, value FROM mca.params_learned WHERE profile = %s", (profile,))}
        if not learned:
            raise ValueError(f"learned profile '{profile}' not found in mca.params_learned")
        d.update(learned)
    d.update(overrides)
    names = {f.name for f in fields(Params)}
    return Params(**{k: v for k, v in d.items() if k in names})


def load_rates(conn, **overrides) -> Rates:
    d = {k: float(v) for k, v in conn.execute("SELECT key, value FROM mca.rates")}
    d.update(overrides)
    names = {f.name for f in fields(Rates)}
    kw = {k: v for k, v in d.items() if k in names}
    kw["ht_crossing_each"] = {int(k): float(v) for k, v in conn.execute("SELECT kv, cost_cr FROM mca.ht_rates")}
    return Rates(**kw)


# ---------------------------------------------------------------- features along a line
_CTE = """WITH qb AS (SELECT l AS line, CASE WHEN %(clip)s > 0 THEN ST_Buffer(l, %(clip)s) ELSE l END AS clip
                    FROM (SELECT ST_SetSRID(ST_GeomFromWKB(%(w)s), 4326) AS l) q)"""

_LINEAR = {   # kind -> (view, attribute select)
    "streams": ("mca.v_stream v", "v.kind, jsonb_build_object('width_m', v.width_m, 'name', v.rivname)"),
    "roads": ("mca.v_road v", "'road', jsonb_build_object('highway', v.highway, 'name', v.name, 'group', v.grp, 'width_m', v.width_m)"),
    "ht": ("mca.v_ht v", "'ht', jsonb_build_object('kv', v.kv, 'voltage_v', v.voltage_v)"),
}


LULC_TABLE = "osm_india.bhuvan_sisdp_phase2_lulc_10k_2016_2019"
_LULC_PRIO = {"Forest": 4}      # everything else 6


def _lulc_features(conn, arg: dict, area: bool, dst_crs: str) -> list[Feature]:
    """Land-use polygons of the LULC layer that matter, each classed by the longest matching key of mca.lulc_weight.
    line probe  -> 'nogo' / 'caution' polygons only (rule checks and the caution list)
    area probe  -> 'nogo' polygons, and every polygon with weight > 1 as kind 'lulc' (route-generation cost)"""
    from common.lulc import decode
    if conn.execute("SELECT to_regclass(%s) IS NULL OR to_regclass('mca.lulc_weight') IS NULL", (LULC_TABLE,)).fetchone()[0]:
        return []                     # layer not loaded, or scripts/db_init.py not run yet: no land-use rules
    where = "w.rule = 'nogo' OR (w.rule <> 'ignore' AND w.weight > 1)" if area else "w.rule IN ('nogo', 'caution')"
    q = f"""{_CTE}
      SELECT l.reg_descri, w.rule, w.weight, ST_AsBinary(ST_Intersection(l.geom, qb.clip))
      FROM {LULC_TABLE} l, qb,
           LATERAL (SELECT rule, weight FROM mca.lulc_weight k WHERE l.reg_descri LIKE k.key || '%%'
                    ORDER BY length(k.key) DESC LIMIT 1) w
      WHERE l.geom && qb.line AND ST_Intersects(l.geom, qb.line) AND ({where})"""
    out = []
    for code, rule, weight, wkb in conn.execute(q, arg):
        g = shapely.from_wkb(bytes(wkb))
        if g.is_empty or g.geom_type not in ("Polygon", "MultiPolygon", "GeometryCollection"):
            continue
        d = decode(code)
        group = d.l1_group if d else "Unknown"
        g = project(g, _SRC, dst_crs)
        label = f"{code} ({group})"
        if rule == "nogo":
            out.append(Feature("nogo", g, {"layer_key": f"lulc:{group}", "name": label, "priority": _LULC_PRIO.get(group, 6)}))
        elif area:
            out.append(Feature("lulc", g, {"weight": float(weight), "code": code}))
        else:
            out.append(Feature("caution", g, {"layer_key": f"lulc:{group}", "name": label, "priority": _LULC_PRIO.get(group, 6)}))
    return out


def load_features(conn, line_wgs: LineString, dst_crs: str) -> list[Feature]:
    """All mapped features that cross the line (EPSG:4326 in), returned in dst_crs (metres)."""
    return _load(conn, line_wgs, _CLIP_DEG, dst_crs)


def load_nogo_area(conn, area_wgs, dst_crs: str) -> list[Feature]:
    """Only the no-go areas inside a (large) polygon, as 'nogo' features. The coarse, wide first stage of route generation needs nothing
    else, and loading every road, stream and land-use polygon of a 100 km corridor would cost a great deal of time and memory."""
    arg = {"w": shapely.to_wkb(area_wgs), "clip": 0}
    q = f"""{_CTE}
      SELECT v.layer_key, v.name, v.buffer_m, ST_Dimension(v.geom), v.priority,
             ST_AsBinary(CASE WHEN ST_Dimension(v.geom) = 2 THEN ST_Intersection(ST_MakeValid(v.geom), qb.clip) ELSE v.geom END)
      FROM mca.v_constraint v, qb
      WHERE v.rule = 'nogo' AND v.geom && qb.line
        AND ((ST_Dimension(v.geom) = 2 AND ST_Intersects(ST_MakeValid(v.geom), qb.line))
          OR (ST_Dimension(v.geom) < 2 AND ST_DWithin(v.geom::geography, qb.line::geography, GREATEST(v.buffer_m, 1))))"""
    out = []
    for key, name, buf, dim, prio, wkb in conn.execute(q, arg):
        g = shapely.from_wkb(bytes(wkb))
        if g.is_empty:
            continue
        g = project(g, _SRC, dst_crs)
        if dim < 2 and float(buf) > 0:
            g = g.buffer(float(buf))
        out.append(Feature("nogo", g, {"layer_key": key, "name": f"{key}: {name or ''}".strip(), "priority": prio}))
    # land-use classes switched to no-go (forest, reserve forest ...) are no-go here too: otherwise the coarse stage finds a way the detailed one forbids
    out += [f for f in _lulc_features(conn, arg, True, dst_crs) if f.kind == "nogo"]
    return out


def load_features_area(conn, area_wgs, dst_crs: str) -> list[Feature]:
    """All mapped features inside a polygon (EPSG:4326 in), clipped to it, returned in dst_crs. Used by route generation."""
    return _load(conn, area_wgs, 0, dst_crs)


def _load(conn, probe, clip_deg: float, dst_crs: str) -> list[Feature]:
    arg = {"w": shapely.to_wkb(probe), "clip": clip_deg}
    feats: list[Feature] = _lulc_features(conn, arg, clip_deg == 0, dst_crs)
    for _, (src, sel) in _LINEAR.items():
        q = (f"{_CTE} SELECT {sel}, ST_AsBinary(ST_Intersection(v.geom, qb.clip)) "
             f"FROM {src}, qb WHERE v.geom && qb.line AND ST_Intersects(v.geom, qb.line)")
        for kind, attrs, wkb in conn.execute(q, arg):
            g = shapely.from_wkb(bytes(wkb))
            if not g.is_empty:
                feats.append(Feature(kind, project(g, _SRC, dst_crs), {k: v for k, v in attrs.items()}))
    q = f"""{_CTE}
      SELECT v.layer_key, v.name, v.rule, v.buffer_m, v.priority, ST_Dimension(v.geom),
             ST_AsBinary(CASE WHEN ST_Dimension(v.geom) = 2
                              THEN ST_Intersection(ST_MakeValid(v.geom), qb.clip) ELSE v.geom END)
      FROM mca.v_constraint v, qb
      WHERE v.geom && ST_Expand(qb.line, 0.01)
        AND ((ST_Dimension(v.geom) = 2 AND ST_Intersects(ST_MakeValid(v.geom), qb.line))
          OR (ST_Dimension(v.geom) < 2 AND ST_DWithin(v.geom::geography, qb.line::geography, GREATEST(v.buffer_m, 1))))"""
    tiers = [(t, d, r) for t, d, r in conn.execute("SELECT tier, max_dist_m, rule FROM mca.heritage_tier")]
    for key, name, rule, buf, prio, dim, wkb in conn.execute(q, arg):
        g = shapely.from_wkb(bytes(wkb))
        if g.is_empty:
            continue
        g = project(g, _SRC, dst_crs)
        label = f"{key}: {name or ''}".strip()
        if rule == "tiered":
            for tier, trule, ring in tier_rings(g, tiers):
                feats.append(Feature(trule, ring, {"layer_key": f"{key}:{tier}", "name": label, "priority": prio}))
            continue
        if dim < 2 and float(buf) > 0:
            g = g.buffer(float(buf))
        feats.append(Feature(rule, g, {"layer_key": key, "name": label, "priority": prio}))
    return feats


def tier_rings(geom, tiers):
    """Concentric rings around a monument: [(tier, rule, ring_geometry)], nearest first (each metre counted once)."""
    out, prev = [], None
    for tier, dist, rule in sorted(tiers, key=lambda t: t[1]):
        disc = geom.buffer(float(dist))
        out.append((tier, rule, disc if prev is None else disc.difference(prev)))
        prev = disc
    return out


def load_building_grid(conn, bbox_wgs, p):
    """House and street-way counts per ~30 m cell for bbox (west, south, east, north), from the Google Open Buildings tiles
    (confidence >= p.building_min_confidence) and the OSM street network."""
    from mca_engine.raster.buildings import BuildingGrid, CELL_DEG
    w, s, e, n = bbox_wgs
    cols, rows = int(np.ceil((e - w) / CELL_DEG)) + 1, int(np.ceil((n - s) / CELL_DEG)) + 1
    prm = {"w": w, "s": s, "e": e, "n": n, "d": CELL_DEG, "conf": p.building_min_confidence}
    counts = np.zeros((rows, cols), dtype=np.float32)
    for cx, cy, k in conn.execute("""SELECT floor((ST_X(ct) - %(w)s) / %(d)s)::int, floor((%(n)s - ST_Y(ct)) / %(d)s)::int, count(*)
        FROM (SELECT ST_Centroid(geom) AS ct FROM mca.v_buildings
              WHERE geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326) AND confidence >= %(conf)s) t GROUP BY 1, 2""", prm):
        if 0 <= cy < rows and 0 <= cx < cols:
            counts[cy, cx] += k
    ways = np.zeros((rows, cols), dtype=np.float32)
    for cx, cy, k in conn.execute("""SELECT floor((ST_X(ct) - %(w)s) / %(d)s)::int, floor((%(n)s - ST_Y(ct)) / %(d)s)::int, count(*)
        FROM (SELECT ST_Centroid(geom) AS ct FROM osm_india.roads
              WHERE geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)
                AND highway IN ('residential','living_street','service','tertiary','secondary','unclassified','pedestrian')) t GROUP BY 1, 2""", prm):
        if 0 <= cy < rows and 0 <= cx < cols:
            ways[cy, cx] += k
    return BuildingGrid(counts, ways, w, n, CELL_DEG)


def buildings_near(conn, line_wgs: LineString, dist_m: float) -> tuple[int, float]:
    n, a = conn.execute("SELECT n, footprint_m2 FROM mca.buildings_near(ST_SetSRID(ST_GeomFromWKB(%s), 4326), %s)",
                        (shapely.to_wkb(line_wgs), dist_m)).fetchone()
    return int(n), float(a)


# ---------------------------------------------------------------- save a run
def save_run(conn, note: str, dem: str, params: Params, rates: Rates, lines_wgs: dict, results: list,
             ranking: dict, social: dict | None = None, details: dict | None = None, summary: dict | None = None) -> int:
    """Insert run + lines + results. One transaction. Returns run_id."""
    run_id = conn.execute("INSERT INTO mca.runs(note, dem, params, rates, summary) VALUES (%s,%s,%s::jsonb,%s::jsonb,%s::jsonb) RETURNING run_id",
                          (note, dem, json.dumps(dataclasses.asdict(params)), json.dumps(dataclasses.asdict(rates)),
                           json.dumps(summary) if summary is not None else None)).fetchone()[0]
    rank = {row["line"]: row["rank"] for row in ranking["ranked"]}
    for r in results:
        line_id = conn.execute(
            "INSERT INTO mca.manual_lines(run_id, name, geom) VALUES (%s,%s,ST_SetSRID(ST_GeomFromWKB(%s),4326)) RETURNING line_id",
            (run_id, r.line_id, shapely.to_wkb(lines_wgs[r.line_id]))).fetchone()[0]
        n, area = (social or {}).get(r.line_id, (None, None))
        conn.execute("INSERT INTO mca.line_results(run_id,line_id,length_m,total_cr,compliant,rank,cost,buildings_in_row,building_footprint_m2,detail) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb)",
                     (run_id, line_id, r.length_m, r.total_cr, r.compliant, rank.get(r.line_id),
                      json.dumps(r.cost), n, area, json.dumps((details or {}).get(r.line_id))))
        conn.cursor().executemany("INSERT INTO mca.line_violations(line_id,kind,ch_from,ch_to,detail) VALUES (%s,%s,%s,%s,%s)",
                                  [(line_id, v["kind"], v["from"], v["to"], v["detail"]) for v in r.violations])
        conn.cursor().executemany("INSERT INTO mca.line_structures(line_id,type,ch_from,ch_to,length_m) VALUES (%s,%s,%s,%s,%s)",
                                  [(line_id, s["type"], s["from"], s["to"], s["length_m"]) for s in r.structures])
        conn.cursor().executemany("INSERT INTO mca.line_crossings(line_id,kind,chainage,cost_cr,note,weight) VALUES (%s,%s,%s,%s,%s,%s)",
                                  [(line_id, c["kind"], c["chainage"], c["cost_cr"], c["note"], c.get("weight")) for c in r.crossings])
        conn.cursor().executemany("INSERT INTO mca.line_cautions(line_id,layer_key,name,ch_from,ch_to,priority) VALUES (%s,%s,%s,%s,%s,%s)",
                                  [(line_id, c["layer_key"], c["name"], c["from"], c["to"], c.get("priority")) for c in r.cautions])
    conn.commit()
    return run_id
