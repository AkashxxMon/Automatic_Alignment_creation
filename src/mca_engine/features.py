"""Crossings of an alignment with mapped features.

Feature kinds (attrs in brackets):
  river_major (width_m)  river centreline  -> major bridge, span = width / sin(crossing angle); skew rule
  stream_minor (width_m) stream centreline -> minor bridge/culvert
  road*                  road centreline   -> RUB if formation >= rub_min_fill_m above ground else ROB
  ht (kv)                HT line           -> tower-raising cost by voltage
  nogo (name)            polygon           -> hard violation if the alignment enters it
  caution (layer_key,name) polygon/buffered point -> reported (count, length) only, not a violation
  station                point             -> handled in evaluate (vertical/station rules)
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
import numpy as np
import shapely
from shapely.geometry import LineString, Point


@dataclass
class Feature:
    kind: str
    geom: object
    attrs: dict = field(default_factory=dict)


@dataclass
class Crossing:
    kind: str
    chainage: float
    angle_deg: float          # acute angle between alignment and feature (90 = perpendicular)
    attrs: dict


def _direction(line: LineString, d: float, half: float = 1.0):
    a = line.interpolate(max(0.0, d - half))
    b = line.interpolate(min(line.length, d + half))
    v = np.array([b.x - a.x, b.y - a.y])
    n = np.hypot(*v)
    return v / n if n > 0 else np.array([1.0, 0.0])


def _points(geom):
    if geom.is_empty:
        return [], False
    if geom.geom_type == "Point":
        return [geom], False
    if geom.geom_type == "MultiPoint":
        return list(geom.geoms), False
    pts, overlap = [], False
    for g in getattr(geom, "geoms", []):
        p, o = _points(g)
        pts += p
        overlap |= o
    if geom.geom_type in ("LineString", "MultiLineString"):
        return [geom.centroid], True
    return pts, overlap


def find_crossings(line: LineString, features: list[Feature], merge_m: float = 0.0):
    """Return (crossings, nogo_hits, cautions, warnings).
    merge_m: river/stream crossings of the same kind closer than this are counted once (reach joints)."""
    crossings, nogo, cautions, warns = [], [], [], []
    for f in features:
        if f.kind in ("station", "lulc"):
            continue
        inter = line.intersection(f.geom)
        if f.kind in ("nogo", "caution"):
            if not inter.is_empty:
                for g in getattr(inter, "geoms", [inter]):
                    if g.geom_type == "LineString":
                        a, b = sorted((line.project(Point(g.coords[0])), line.project(Point(g.coords[-1]))))
                        row = {"name": f.attrs.get("name") or f.kind, "from": a, "to": b}
                        if f.kind == "nogo" and f.attrs.get("layer_key"):
                            row["name"] = f"{f.attrs['layer_key']} {row['name']}"
                        if f.kind == "nogo":
                            nogo.append(row)
                        else:
                            cautions.append({**row, "layer_key": f.attrs.get("layer_key", "caution"), "priority": f.attrs.get("priority") or 5})
            continue
        pts, overlap = _points(inter)
        if overlap:
            warns.append(f"alignment runs along a {f.kind} feature (treated as one crossing at its centre)")
        for pt in pts:
            ch = line.project(pt)
            da = _direction(line, ch)
            df = _direction(f.geom, f.geom.project(pt))
            ang = math.degrees(math.acos(min(1.0, abs(float(da @ df)))))   # 0..90, angle between lines
            crossings.append(Crossing(f.kind, ch, ang, dict(f.attrs)))
    crossings.sort(key=lambda c: c.chainage)
    if merge_m > 0:
        kept, last = [], {}
        for c in crossings:
            if c.kind in ("river_major", "stream_minor") and c.kind in last and c.chainage - last[c.kind] < merge_m:
                continue
            if c.kind in ("river_major", "stream_minor"):
                last[c.kind] = c.chainage
            kept.append(c)
        crossings = kept
    return crossings, nogo, cautions, warns
