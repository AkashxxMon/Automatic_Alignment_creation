"""Water extent mask (JRC Global Surface Water 'extent': 1 = water seen at any time 1984-2021, 30 m, EPSG:4326).

A river/water-body 'width' is the length of the ALIGNMENT that lies inside the mask, so it is measured where the
line actually crosses (skew included). Limits: the mask is Landsat-based (30 m): channels narrower than ~30 m or
under dense cloud/vegetation can be missed -> the class width in mca.stream_class is used as a fallback.
"""
from __future__ import annotations
import numpy as np
import shapely
from pyproj import Transformer
from scipy import ndimage


MAX_LAKE_CELLS = 30_000_000     # the lake analysis (labels, distance transform) takes about 100 bytes per cell


class WaterMask:
    def __init__(self, a: np.ndarray, west: float, north: float, res_deg: float):
        self.a, self.west, self.north, self.res = np.asarray(a) >= 1, float(west), float(north), float(res_deg)

    @classmethod
    def from_geotiff(cls, path: str) -> "WaterMask":
        import rasterio
        with rasterio.open(path) as ds:
            if ds.crs is None or not ds.crs.is_geographic:
                raise ValueError("water mask must be in a geographic CRS (EPSG:4326)")
            return cls(ds.read(1), ds.transform.c, ds.transform.f, abs(ds.transform.a))

    def at(self, lon, lat) -> np.ndarray:
        col = np.floor((np.asarray(lon) - self.west) / self.res).astype(int)
        row = np.floor((self.north - np.asarray(lat)) / self.res).astype(int)
        ok = (row >= 0) & (col >= 0) & (row < self.a.shape[0]) & (col < self.a.shape[1])
        out = np.zeros(len(ok), dtype=bool)
        out[ok] = self.a[row[ok], col[ok]]
        return out

    def lake_mask(self, min_width_m: float = 500.0, min_compactness: float = 0.08) -> "WaterMask":
        """The part of the water that is a lake or reservoir, as another mask. A water body is a lake when its widest point is at least
        min_width_m across AND it is compact (area / extent^2 >= min_compactness): a reservoir is broad, a river, however wide in
        flood, is long and thin. Narrow rivers and the narrow arms of a reservoir are not lakes."""
        key = (min_width_m, min_compactness)
        if getattr(self, "_lake_key", None) == key:
            return self._lake
        a, res = self.a, self.res
        f = 1
        while a.size / (f * f) > MAX_LAKE_CELLS and f < 16:      # a huge raster (a corridor hundreds of km wide) is analysed on a coarser copy:
            f += 1                                               # a lake is at least min_width_m across, so a cell of a few hundred m loses nothing
        if f > 1:
            H, W = (a.shape[0] // f) * f, (a.shape[1] // f) * f
            a = a[:H, :W].reshape(H // f, f, W // f, f).any(axis=(1, 3))
            res = res * f
        lat = self.north - a.shape[0] * res / 2.0
        py, px = res * 110540.0, res * 111320.0 * np.cos(np.radians(lat))
        lab, n = ndimage.label(a, structure=np.ones((3, 3)))
        lake = np.zeros_like(a)
        if n:
            edt = ndimage.distance_transform_edt(np.pad(a, 1, constant_values=False), sampling=(py, px))[1:-1, 1:-1]
            idx = np.arange(1, n + 1)
            width = 2.0 * np.asarray(ndimage.maximum(edt, lab, idx))
            area = np.asarray(ndimage.sum(a, lab, idx)) * py * px
            ext = np.array([np.hypot((o[0].stop - o[0].start) * py, (o[1].stop - o[1].start) * px) for o in ndimage.find_objects(lab)])
            ids = idx[(width >= min_width_m) & (area / np.maximum(ext, 1.0) ** 2 >= min_compactness)]
            lake = np.isin(lab, ids)
        m = WaterMask(lake, self.west, self.north, res)
        self._lake_key, self._lake = key, m
        return m

    def runs_along(self, line, metric_crs: str, step: float = 10.0) -> list[tuple[float, float]]:
        """[(ch_from, ch_to)] stretches of the line (metric CRS) that lie in water."""
        d = np.arange(0.0, line.length + step, step)
        d = d[d <= line.length] if d[-1] > line.length else d
        pts = shapely.line_interpolate_point(line, d)
        lon, lat = Transformer.from_crs(metric_crs, "EPSG:4326", always_xy=True).transform(shapely.get_x(pts), shapely.get_y(pts))
        w = self.at(lon, lat)
        runs, i, n = [], 0, len(w)
        while i < n:
            if w[i]:
                j = i
                while j + 1 < n and w[j + 1]:
                    j += 1
                runs.append((float(max(0.0, d[i] - step / 2)), float(min(line.length, d[j] + step / 2))))
                i = j + 1
            else:
                i += 1
        return runs
