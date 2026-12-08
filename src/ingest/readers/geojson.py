"""Read manual lines / features from GeoJSON and project to a metric CRS."""
from __future__ import annotations
import json
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import transform

from mca_engine.features import Feature


def _project(geom, src_crs: str, dst_crs: str):
    if src_crs == dst_crs:
        return geom
    t = Transformer.from_crs(src_crs, dst_crs, always_xy=True).transform
    return transform(t, geom)


project = _project


def read_lines(path: str, dst_crs: str, src_crs: str = "EPSG:4326", id_field: str = "name"):
    """Return {line_id: LineString} (MultiLineStrings are rejected - draw one continuous line)."""
    out = {}
    for i, f in enumerate(json.load(open(path))["features"]):
        g = shape(f["geometry"])
        if g.geom_type != "LineString":
            raise ValueError(f"feature {i}: expected LineString, got {g.geom_type}")
        out[str(f.get("properties", {}).get(id_field, f"line{i+1}"))] = _project(g, src_crs, dst_crs)
    return out


def read_features(path: str, dst_crs: str, src_crs: str = "EPSG:4326"):
    """Features need a 'kind' property (see mca_engine.features)."""
    feats = []
    for f in json.load(open(path))["features"]:
        props = dict(f.get("properties", {}))
        kind = props.pop("kind")
        feats.append(Feature(kind, _project(shape(f["geometry"]), src_crs, dst_crs), props))
    return feats
