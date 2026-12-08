"""Per-km cost of the formation as a function of formation height h above ground.

h > 0 fill, h < 0 cut.  Rules:
  fill  h >  max_fill_m  -> viaduct   (per-m-of-span rate x 1000 per km)
  cut  -h >  max_cut_m   -> tunnel    (per-km rate)
  otherwise earth + drains, earth scaled by cross-section area vs the 8 m reference
  (the unit-cost sheet assumes 8 m average cut/fill; area = h*(B + s*h)).
Permanent way is added elsewhere (it does not depend on h).
"""
from __future__ import annotations
import numpy as np


def _area(h, B, s):
    return h * (B + s * h)


def unit_costs(h: np.ndarray, p, r) -> dict[str, np.ndarray]:
    """Return per-km cost arrays (Cr/km) for each item, same shape as h."""
    h = np.asarray(h, dtype=float)
    mag = np.maximum(np.abs(h), p.min_effective_height_m)
    area_ref = _area(p.ref_height_m, p.formation_width_m, p.fill_side_slope)
    area = np.where(h >= 0,
                    _area(mag, p.formation_width_m, p.fill_side_slope),
                    _area(mag, p.formation_width_m, p.cut_side_slope))
    viaduct = h > p.max_fill_m
    tunnel = -h > p.max_cut_m
    earthy = ~(viaduct | tunnel)
    tf = p.track_factor
    return {
        "earth": np.where(earthy, r.earth_per_km * area / area_ref, 0.0),
        "drains": np.where(earthy, r.drains_per_km, 0.0),
        "viaduct": np.where(viaduct, r.viaduct_per_m * 1000.0 * tf, 0.0),
        "tunnel": np.where(tunnel, r.tunnel_per_km * tf, 0.0),
    }


def total_unit_cost(h, p, r, prefer: bool = False) -> np.ndarray:
    """Total per-km cost at formation height h. prefer=True is for FITTING the grade line only: earthwork beyond cut_target_m of cut or
    fill_target_m of bank costs more (earth_excess_premium per target-depth beyond), so the line follows the ground and goes deeper or higher
    only where it has to. The cost that is reported never includes the premium."""
    u = unit_costs(h, p, r)
    if prefer and getattr(p, "earth_excess_premium", 0.0) > 0:
        h = np.asarray(h, dtype=float)
        excess = np.where(h >= 0, np.maximum(h - p.fill_target_m, 0.0) / p.fill_target_m, np.maximum(-h - p.cut_target_m, 0.0) / p.cut_target_m)
        u = dict(u, earth=u["earth"] * (1.0 + p.earth_excess_premium * excess))
    return sum(u.values())


def classify(h, p) -> np.ndarray:
    """'viaduct' / 'tunnel' / 'earth' per sample."""
    h = np.asarray(h)
    return np.where(h > p.max_fill_m, "viaduct", np.where(-h > p.max_cut_m, "tunnel", "earth"))
