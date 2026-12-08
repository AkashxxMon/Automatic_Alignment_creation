"""Read alignments / points from an uploaded vector file (GeoJSON, KML, KMZ, zipped Shapefile, GeoPackage, GML).

GeoJSON is read directly; everything else is converted to GeoJSON (EPSG:4326) by GDAL's ogr2ogr, run without a shell.
Z values are dropped. Uploaded files are untrusted data: they are only parsed, never executed.
"""
from __future__ import annotations
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import shapely
from shapely.geometry import LineString, MultiLineString, Point, shape
from shapely.ops import linemerge

SUFFIXES = (".geojson", ".json", ".kml", ".kmz", ".zip", ".shp", ".gpkg", ".gml")


def _geojson(path: Path) -> dict:
    if path.suffix.lower() in (".geojson", ".json"):
        return json.loads(path.read_text(encoding="utf-8"))
    if not shutil.which("ogr2ogr"):
        raise RuntimeError("ogr2ogr (gdal-bin) is needed to read this file type")
    src = f"/vsizip/{path}" if path.suffix.lower() == ".zip" else str(path)
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "out.geojson"
        r = subprocess.run(["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", "-dim", "XY", str(out), src],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not out.exists():
            raise ValueError(f"cannot read the file: {r.stderr.strip()[:300]}")
        return json.loads(out.read_text(encoding="utf-8"))


def _feats(path: Path):
    for i, f in enumerate(_geojson(path).get("features", [])):
        if f.get("geometry"):
            props = f.get("properties") or {}
            name = next((str(props[k]) for k in ("name", "Name", "NAME", "id", "ID") if props.get(k) not in (None, "")), None)
            yield i, name, shapely.force_2d(shape(f["geometry"]))


def read_alignments(path: str | Path) -> list[tuple[str, LineString]]:
    """[(name, LineString in lon/lat)]. A MultiLineString is merged into one line when its parts join end to end,
    otherwise each part becomes its own alignment. Polygons/points are ignored."""
    out: list[tuple[str, LineString]] = []
    for i, name, g in _feats(Path(path)):
        base = name or f"line{len(out) + 1}"
        if isinstance(g, LineString):
            out.append((base, g))
        elif isinstance(g, MultiLineString):
            m = linemerge(g)
            parts = [m] if isinstance(m, LineString) else list(m.geoms)
            out += [(base if len(parts) == 1 else f"{base}_{k + 1}", p) for k, p in enumerate(parts)]
    return [(n, g) for n, g in out if len(g.coords) >= 2 and g.length > 0]


def read_points(path: str | Path) -> list[tuple[str, float, float]]:
    """Points for route generation: the first two Point features, or the two ends of the first line."""
    pts, line = [], None
    for _, name, g in _feats(Path(path)):
        if isinstance(g, Point):
            pts.append((name or f"P{len(pts) + 1}", g.x, g.y))
        elif isinstance(g, LineString) and line is None:
            line = g
    if len(pts) >= 2:
        return pts[:2]
    if line is not None:
        a, b = line.coords[0], line.coords[-1]
        return [("A", a[0], a[1]), ("B", b[0], b[1])]
    raise ValueError("the file has neither two points nor a line to take the ends from")
