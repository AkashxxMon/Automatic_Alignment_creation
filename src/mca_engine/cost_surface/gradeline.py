"""Cost-optimal formation level along a profile (dynamic programming over PVIs).

The grade line is piecewise linear: PVIs every ~pvi_spacing_m (so grade sections are at least that long -
a placeholder for the missing 'minimum grade length' rule). State = formation level at a PVI on a vertical
grid (grade_dz_m). Between two PVIs the gradient must not exceed the allowed gradient of that section
(ruling gradient, reduced on curves by 70/R: max_grade array), and the section cost is summed over the
20 m samples inside it, so earthwork / viaduct / tunnel follow the real ground.

Vertical-curve rounding (versine <= L^2/8Rv ~ 5 cm) is ignored in the levels.
Not modelled: HFL + freeboard, station yard grades, max grade length.
"""
from __future__ import annotations
import numpy as np
from .earthwork import total_unit_cost


def node_indices(n: int, step: int) -> list[int]:
    idx = list(range(0, n - 1, step))
    if (n - 1 - idx[-1]) < step / 2 and len(idx) > 1:
        idx[-1] = n - 1              # merge a short tail into the previous section
    else:
        idx.append(n - 1)
    return idx


def fit_gradeline(ground: np.ndarray, ds: float, p, r, max_grade: np.ndarray | None = None):
    """Return (formation level per sample, PVI sample indices)."""
    n = len(ground)
    if max_grade is None:
        max_grade = np.full(n - 1, p.ruling_gradient)
    nodes = node_indices(n, max(1, int(round(p.pvi_spacing_m / ds))))
    dz = p.grade_dz_m
    zmin = np.min(ground) - p.max_cut_m - 2 * dz
    zmax = np.max(ground) + p.max_fill_m + 2 * dz
    m = int(np.ceil((zmax - zmin) / dz)) + 1
    levels = zmin + dz * np.arange(m)

    dp = np.zeros(m)
    backs = []
    for a, b in zip(nodes[:-1], nodes[1:]):
        T = b - a + 1
        f = np.arange(T) / (b - a)
        w = np.full(T, ds / 1000.0)
        w[0] = w[-1] = ds / 2000.0
        K = int(np.floor(max_grade[a:b].min() * (b - a) * ds / dz + 1e-9))
        gr = ground[a:b + 1]
        new = np.full(m, np.inf)
        back = np.zeros(m, dtype=np.int16)
        for d in range(-K, K + 1):
            j = np.arange(max(0, -d), min(m, m - d))
            z = levels[j][:, None] + (d * dz) * f[None, :] - gr[None, :]
            c = total_unit_cost(z, p, r, prefer=True) @ w + dp[j]
            tgt = j + d
            better = c < new[tgt]
            new[tgt[better]] = c[better]
            back[tgt[better]] = d
        dp = new
        backs.append(back)
    s = int(np.argmin(dp))
    path = [s]
    for back in reversed(backs):
        s -= int(back[s])
        path.append(s)
    path.reverse()
    formation = np.interp(np.arange(n), nodes, levels[path])
    return formation, nodes
