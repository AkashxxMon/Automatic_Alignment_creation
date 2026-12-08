"""Build a corridor DEM (UTM, metres, 30 m) from public no-key sources.

  copernicus : Copernicus GLO-30 DSM (AWS open data, ~30 m, EGM2008 heights)  <- default
  srtm       : SRTM 1-arc-second via AWS terrain tiles ('skadi', void-filled)

Both are SURFACE models (tree canopy / buildings included, not bare earth) -> heights are biased high in forest and
built-up areas. Only the tiles/windows the corridor needs are read (cloud-optimised GeoTIFF range reads).
"""
from __future__ import annotations
import math
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject
from pyproj import Transformer

NODATA = -9999.0


def _tiles(bbox):
    w, s, e, n = bbox
    return [(la, lo) for la in range(math.floor(s), math.floor(n) + 1) for lo in range(math.floor(w), math.floor(e) + 1)]


def _url(source: str, lat: int, lon: int) -> str:
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    if source == "copernicus":
        t = f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"
        return f"/vsicurl/https://copernicus-dem-30m.s3.amazonaws.com/{t}/{t}.tif"
    if source == "srtm":
        t = f"{ns}{abs(lat):02d}{ew}{abs(lon):03d}"
        return f"/vsigzip//vsicurl/https://elevation-tiles-prod.s3.amazonaws.com/skadi/{ns}{abs(lat):02d}/{t}.hgt.gz"
    raise ValueError(f"unknown source {source}")


def utm_epsg(lon: float, lat: float) -> str:
    return f"EPSG:{(32600 if lat >= 0 else 32700) + int((lon + 180) // 6) + 1}"


def build_dem(bbox_wgs, out_path: str, source: str = "copernicus", res: float = 30.0, max_cells: int = 40_000_000) -> dict:
    """bbox_wgs = (west, south, east, north) degrees. Writes a GeoTIFF in the UTM zone of the bbox centre."""
    w, s, e, n = bbox_wgs
    crs = utm_epsg((w + e) / 2, (s + n) / 2)
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    xs, ys = [], []
    for t in np.linspace(0, 1, 21):                       # densified edges
        for lon, lat in ((w + t * (e - w), s), (w + t * (e - w), n), (w, s + t * (n - s)), (e, s + t * (n - s))):
            x, y = tr.transform(lon, lat); xs.append(x); ys.append(y)
    x0, x1 = math.floor(min(xs) / res) * res, math.ceil(max(xs) / res) * res
    y0, y1 = math.floor(min(ys) / res) * res, math.ceil(max(ys) / res) * res
    width, height = int((x1 - x0) / res), int((y1 - y0) / res)
    if width * height > max_cells:
        raise ValueError(f"DEM would be {width}x{height} cells (> {max_cells}); use a narrower corridor")
    dst = np.full((height, width), NODATA, dtype="float32")
    dst_tf = from_origin(x0, y1, res, res)
    used, missing = [], []
    src_nd = -32768.0 if source == "srtm" else None
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT="60", GDAL_HTTP_MAX_RETRY="3"):
        for lat, lon in _tiles(bbox_wgs):
            try:
                with rasterio.open(_url(source, lat, lon)) as ds:
                    reproject(rasterio.band(ds, 1), dst, dst_transform=dst_tf, dst_crs=crs, src_nodata=src_nd,
                              dst_nodata=NODATA, resampling=Resampling.bilinear, init_dest_nodata=False)
                used.append((lat, lon))
            except rasterio.errors.RasterioIOError:       # tile does not exist (e.g. open sea)
                missing.append((lat, lon))
    if not used:
        raise RuntimeError("no DEM tiles could be read (network? area outside coverage?)")
    with rasterio.open(out_path, "w", driver="GTiff", height=height, width=width, count=1, dtype="float32", crs=crs,
                       transform=dst_tf, nodata=NODATA, compress="deflate", tiled=True) as o:
        o.write(dst, 1)
        o.update_tags(SOURCE=source, DATUM="EGM2008 orthometric (surface model: canopy/buildings included)", RES_M=str(res))
    valid = dst != NODATA
    return {"path": out_path, "crs": crs, "size": (width, height), "tiles": used, "missing_tiles": missing,
            "void_share": float(1 - valid.mean()), "zmin": float(dst[valid].min()), "zmax": float(dst[valid].max())}


def build_water(bbox_wgs, out_path: str) -> dict:
    """JRC Global Surface Water 'extent' (max extent ever, 30 m) for the bbox, written as EPSG:4326 uint8 (1 = water)."""
    from rasterio.merge import merge
    w, s, e, n = bbox_wgs
    names = set()
    for lat in (s, n):
        for lon in (w, e):
            la, lo = math.ceil(lat / 10) * 10 if lat % 10 else int(lat) + 10, math.floor(lon / 10) * 10
            names.add((la if lat % 10 else (int(lat) // 10) * 10 + 10, lo))
    dss, missing = [], []
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT="60", GDAL_HTTP_MAX_RETRY="3"):
        for la, lo in sorted(names):
            tag = f"{abs(lo)}{'E' if lo >= 0 else 'W'}_{abs(la)}{'N' if la >= 0 else 'S'}"
            url = f"/vsicurl/https://storage.googleapis.com/global-surface-water/downloads2021/extent/extent_{tag}v1_4_2021.tif"
            try:
                dss.append(rasterio.open(url))
            except rasterio.errors.RasterioIOError:
                missing.append(tag)
        if not dss:
            raise RuntimeError("no water-extent tiles could be read")
        try:
            arr, tf = merge(dss, bounds=(w, s, e, n), nodata=0)
        finally:
            for d in dss:
                d.close()
    with rasterio.open(out_path, "w", driver="GTiff", height=arr.shape[1], width=arr.shape[2], count=1, dtype=arr.dtype,
                       crs="EPSG:4326", transform=tf, compress="deflate") as o:
        o.write(arr[0], 1)
        o.update_tags(SOURCE="JRC Global Surface Water v1.4 extent (max water extent 1984-2021)")
    return {"path": out_path, "size": arr.shape[1:], "water_share": float((arr[0] >= 1).mean()), "missing_tiles": missing}
