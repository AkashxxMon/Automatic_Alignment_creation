"""Minimal north-up DEM grid with bilinear sampling (projected CRS, metres)."""
from __future__ import annotations
import numpy as np


class GridDEM:
    def __init__(self, z: np.ndarray, x0: float, y0: float, res: float, nodata=None, crs: str | None = None):
        """z[row, col]; (x0, y0) = top-left corner; res = square cell size (m)."""
        z = np.asarray(z, dtype=float).copy()
        if nodata is not None:
            z[z == nodata] = np.nan
        self.z, self.x0, self.y0, self.res = z, float(x0), float(y0), float(res)
        self.crs = crs

    @classmethod
    def from_geotiff(cls, path: str, band: int = 1) -> "GridDEM":
        import rasterio
        with rasterio.open(path) as ds:
            t = ds.transform
            if ds.crs is None or ds.crs.is_geographic:
                raise ValueError("DEM must be in a projected CRS (metres); reproject first")
            if abs(abs(t.a) - abs(t.e)) > 1e-6 or t.b or t.d:
                raise ValueError("DEM must be north-up with square cells")
            return cls(ds.read(band), t.c, t.f, abs(t.a), ds.nodata, ds.crs.to_string())

    def sample(self, x, y) -> np.ndarray:
        """Bilinear elevation; NaN outside the grid or where any neighbour is nodata."""
        x, y = np.atleast_1d(x).astype(float), np.atleast_1d(y).astype(float)
        fx = (x - self.x0) / self.res - 0.5
        fy = (self.y0 - y) / self.res - 0.5
        c0, r0 = np.floor(fx).astype(int), np.floor(fy).astype(int)
        h, w = self.z.shape
        inside = (c0 >= 0) & (r0 >= 0) & (c0 + 1 < w) & (r0 + 1 < h)
        c0c, r0c = np.clip(c0, 0, w - 2), np.clip(r0, 0, h - 2)
        tx, ty = fx - c0, fy - r0
        z = self.z
        v = (z[r0c, c0c] * (1 - tx) * (1 - ty) + z[r0c, c0c + 1] * tx * (1 - ty)
             + z[r0c + 1, c0c] * (1 - tx) * ty + z[r0c + 1, c0c + 1] * tx * ty)
        return np.where(inside, v, np.nan)
