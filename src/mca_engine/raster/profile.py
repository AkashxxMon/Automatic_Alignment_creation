from __future__ import annotations
from dataclasses import dataclass
import numpy as np
import shapely
from shapely.geometry import LineString


@dataclass
class Profile:
    ch: np.ndarray        # chainage (m), uniform spacing, includes both ends
    x: np.ndarray
    y: np.ndarray
    ground: np.ndarray    # NaNs already filled by interpolation
    gaps: list            # [(ch_start, ch_end)] where the DEM had no data (filled)

    @property
    def ds(self) -> float:
        return float(self.ch[1] - self.ch[0])


def sample_profile(line: LineString, dem, spacing: float) -> Profile:
    """Uniform samples (spacing <= requested) along the line; ground from DEM."""
    L = line.length
    n = max(2, int(np.ceil(L / spacing)) + 1)
    ch = np.linspace(0.0, L, n)
    pts = shapely.line_interpolate_point(line, ch)
    x, y = shapely.get_x(pts), shapely.get_y(pts)
    z = dem.sample(x, y)
    bad = np.isnan(z)
    if bad.all():
        raise ValueError("line lies completely outside DEM coverage / nodata")
    gaps = []
    if bad.any():
        z = np.interp(ch, ch[~bad], z[~bad])
        idx = np.flatnonzero(bad)
        start = prev = idx[0]
        for i in idx[1:]:
            if i != prev + 1:
                gaps.append((float(ch[start]), float(ch[prev])))
                start = i
            prev = i
        gaps.append((float(ch[start]), float(ch[prev])))
    return Profile(ch, x, y, z, gaps)
