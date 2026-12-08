"""Houses and towns from building footprints.

BuildingGrid holds how many buildings (and how many street ways) fall in each ~30 m cell of an area, in lon/lat. From it:
  * strip_count : the houses inside the corridor a line will need (a strip of corridor_width_m around it) = houses to be removed;
  * density     : smoothed buildings per km2, for the generated routes' cost surface;
  * urban_mask  : towns and cities = large, dense clusters of buildings that also have a street network (a village is smaller and
                  is simply expensive through the house count; a town or city is gone around).
"""
from __future__ import annotations
import numpy as np
from scipy import ndimage

CELL_DEG = 0.00027          # ~30 m


class BuildingGrid:
    def __init__(self, counts: np.ndarray, ways: np.ndarray, west: float, north: float, cell_deg: float = CELL_DEG):
        self.counts = np.asarray(counts, dtype=np.float32)
        self.ways = np.asarray(ways, dtype=np.float32)
        self.west, self.north, self.cell = float(west), float(north), float(cell_deg)
        lat = self.north - self.counts.shape[0] * self.cell / 2.0
        self.dy = self.cell * 110540.0
        self.dx = self.cell * 111320.0 * np.cos(np.radians(lat))
        self._urban_key, self._urban = None, None

    @property
    def cell_km2(self) -> float:
        return self.dx * self.dy / 1e6

    # ------------------------------------------------------------------------------------------------ sampling
    def index(self, lon, lat):
        col = np.floor((np.asarray(lon) - self.west) / self.cell).astype(int)
        row = np.floor((self.north - np.asarray(lat)) / self.cell).astype(int)
        ok = (row >= 0) & (col >= 0) & (row < self.counts.shape[0]) & (col < self.counts.shape[1])
        return row, col, ok

    def sample(self, arr: np.ndarray, lon, lat) -> np.ndarray:
        row, col, ok = self.index(lon, lat)
        out = np.zeros(len(ok), dtype=arr.dtype)
        out[ok] = arr[row[ok], col[ok]]
        return out

    # ------------------------------------------------------------------------------------------------ houses
    def density(self, sigma_m: float = 100.0, arr: np.ndarray | None = None) -> np.ndarray:
        """Smoothed count per km2."""
        a = self.counts if arr is None else arr
        return ndimage.gaussian_filter(a, sigma=(sigma_m / self.dy, sigma_m / self.dx), mode="constant") / self.cell_km2

    def strip_count(self, line_lonlat, half_width_m: float) -> int:
        """Buildings in the cells whose centre is within half_width_m of the line (lon/lat LineString): the houses a corridor of
        2 x half_width_m along it would take."""
        from rasterio.features import rasterize
        from affine import Affine
        rows, cols = self.counts.shape
        x0, y0, x1, y1 = line_lonlat.bounds
        pad = int(np.ceil(half_width_m / min(self.dx, self.dy))) + 2
        c0 = max(0, int(np.floor((x0 - self.west) / self.cell)) - pad)
        c1 = min(cols, int(np.floor((x1 - self.west) / self.cell)) + pad + 1)
        r0 = max(0, int(np.floor((self.north - y1) / self.cell)) - pad)
        r1 = min(rows, int(np.floor((self.north - y0) / self.cell)) + pad + 1)
        if c1 <= c0 or r1 <= r0:
            return 0
        tf = Affine(self.cell, 0, self.west + c0 * self.cell, 0, -self.cell, self.north - r0 * self.cell)
        on_line = rasterize([(line_lonlat, 1)], out_shape=(r1 - r0, c1 - c0), transform=tf, fill=0, all_touched=True, dtype="uint8") > 0
        if not on_line.any():
            return 0
        d = ndimage.distance_transform_edt(~on_line, sampling=(self.dy, self.dx))
        return int(self.counts[r0:r1, c0:c1][d <= half_width_m].sum())

    # ------------------------------------------------------------------------------------------------ towns and cities
    def urban_mask(self, p) -> tuple[np.ndarray, list[dict]]:
        """(mask, towns). A built-up area is dense in buildings and has a street network; it is a town / city when it is also big
        (area and number of buildings). Villages are smaller and are not in the mask."""
        key = (p.urban_density_per_km2, p.urban_streets_per_km2, p.urban_min_area_km2, p.urban_min_buildings)
        if self._urban_key == key:
            return self._urban
        dens = self.density(250.0)
        streets = self.density(250.0, self.ways)
        dense = (dens >= p.urban_density_per_km2) & (streets >= p.urban_streets_per_km2)
        grow = max(1, int(round(150.0 / min(self.dx, self.dy))))                 # bridge small gaps inside a town
        lab, n = ndimage.label(ndimage.binary_dilation(dense, iterations=grow), structure=np.ones((3, 3)))
        mask = np.zeros(dense.shape, dtype=bool)
        towns = []
        if n:
            idx = np.arange(1, n + 1)
            area = np.asarray(ndimage.sum(dense, lab, idx)) * self.cell_km2
            blds = np.asarray(ndimage.sum(self.counts, lab, idx))
            objs = ndimage.find_objects(lab)
            for k, i in enumerate(idx):
                if area[k] >= p.urban_min_area_km2 and blds[k] >= p.urban_min_buildings:
                    mask |= lab == i
                    o = objs[k]
                    towns.append({"lon": self.west + (o[1].start + o[1].stop) / 2 * self.cell, "lat": self.north - (o[0].start + o[0].stop) / 2 * self.cell,
                                  "area_km2": round(float(area[k]), 1), "buildings": int(blds[k])})
        self._urban_key, self._urban = key, (mask, towns)
        return self._urban

    def urban_runs_along(self, line_lonlat, p, line_length_m: float, step_m: float = 25.0):
        """[(chainage_from, chainage_to)] stretches of the line (lon/lat) that pass through a town / city; chainage in metres along it,
        scaled from the line's own length."""
        import shapely
        mask, _ = self.urban_mask(p)
        if not mask.any():
            return []
        n = max(2, int(line_length_m / step_m))
        pts = shapely.line_interpolate_point(line_lonlat, np.linspace(0.0, line_lonlat.length, n))
        inside = self.sample(mask, shapely.get_x(pts), shapely.get_y(pts))
        d = np.linspace(0.0, line_length_m, n)
        runs, i = [], 0
        while i < n:
            if inside[i]:
                j = i
                while j + 1 < n and inside[j + 1]:
                    j += 1
                runs.append((float(d[i]), float(d[j])))
                i = j + 1
            else:
                i += 1
        return runs
