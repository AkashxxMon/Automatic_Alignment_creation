"""Layer tensors, the cost surface on the device, and the least-cost distance field.

Solver. cost-to-go d(x) from a source over a cost grid c (cost per cell length; edge cost = mean of the two cells x distance, as in
skimage's MCP_Geometric). Instead of visiting one node at a time (bad for a GPU), every pass relaxes WHOLE LINES at once: along a line,
d[j] = S[j] + cummin(d[k] - S[k]) with S the running sum of the edge costs, which is exact for any number of steps along that line. Rows,
columns and both diagonals are swept in both senses; the passes repeat until nothing changes. The number of passes needed is about the number
of direction changes of the best route (tens), not its length in cells (tens of thousands).
"""
from __future__ import annotations
import math
import numpy as np
import torch

from .device import device

BIG = 1.0e7           # cost of one impassable cell inside the solver (finite, so the running sums stay exact in float64)
LIMIT = 1.0e6         # a distance above this means unreachable
SQ2 = math.sqrt(2.0)

LAYER_KEYS = ("slope", "caution", "road", "ht", "stream", "water", "tunnel", "viaduct", "river_near", "houses", "urban", "lulc", "cls_w",
              "lake", "nogo", "lake_dist", "river")


def layers_to_device(L: dict, corridor=None) -> dict:
    """The layers of a prepared corridor as tensors on the device (one copy, reused by every preset)."""
    dev = device()
    out = {"base": float(L["base"]), "shape": tuple(L["shape"])}
    for k in LAYER_KEYS:
        v = L.get(k)
        if v is None:
            continue
        a = np.asarray(v)
        out[k] = torch.as_tensor(a if a.dtype == bool else a.astype("float32"), device=dev)
    if corridor is not None:
        out["corridor"] = torch.as_tensor(np.asarray(corridor), device=dev)
    return out


def cost_tensor(T: dict, p, slope_x=1.0, caution_x=1.0, lump_x=1.0, water_x=1.0, tunnel_x=1.0, tier_w=None, apply_tier=True, penalty=None,
                extra_block=None) -> torch.Tensor:
    """Same surface as generate.cost_array, computed on the device. Impassable cells are +inf."""
    inf = float("inf")
    mult = torch.clamp(1.0 + p.gen_slope_weight * slope_x * (T["slope"] / p.gen_slope_ref) ** 2, max=p.gen_slope_cap)
    c = T["base"] * mult * torch.where(T["caution"], p.gen_caution_mult * caution_x, 1.0)
    c = c + lump_x * (T["road"] + T["ht"] + T["stream"]) + lump_x * water_x * p.gen_water_mult * T["water"]
    c = c + tunnel_x * p.gen_tunnel_mult * (T["tunnel"] + T["viaduct"] * torch.where(T["river_near"], 1.0, p.gen_valley_viaduct_mult))
    c = c + p.gen_house_mult * T["houses"]
    c = c * torch.where(T["urban"], p.gen_urban_mult, 1.0)
    if "lulc" in T:
        c = c * T["lulc"]
    if penalty is not None:
        c = c * penalty
    if apply_tier and tier_w is not None and math.isfinite(tier_w):
        c = torch.where(T["cls_w"] > tier_w, inf, c)
    c = torch.where(T["lake"], inf, c)
    c = torch.where(T["nogo"], inf, c)
    if extra_block is not None:
        c = torch.where(extra_block, inf, c)
    if "corridor" in T:
        c = torch.where(T["corridor"], c, inf)
    return c


def _scan(d: torch.Tensor, e: torch.Tensor) -> torch.Tensor:
    """Relax along dim 1 (forward): d[j] = min over k<=j of d[k] + sum of e between k and j. e[:, j] is the edge cost into column j."""
    S = torch.cumsum(e, dim=1)
    return S + torch.cummin(d - S, dim=1).values


def _edges_h(c, k=1.0):
    e = torch.zeros_like(c)
    e[:, 1:] = 0.5 * (c[:, 1:] + c[:, :-1]) * k
    return e


def _skew(x: torch.Tensor, fill: float) -> torch.Tensor:
    """Row i shifted right by i, so the diagonals become columns; width W+H-1."""
    H, W = x.shape
    pad = torch.full((H, H), fill, dtype=x.dtype, device=x.device)
    flat = torch.cat([x, pad], dim=1).reshape(-1)[: H * (W + H - 1)]
    return flat.reshape(H, W + H - 1)


def _unskew(s: torch.Tensor, H: int, W: int) -> torch.Tensor:
    flat = torch.cat([s.reshape(-1), torch.zeros(H, dtype=s.dtype, device=s.device)])
    return flat.reshape(H, W + H)[:, :W]


def _both_senses(d, c, k=1.0):
    """Forward and backward line relaxation along dim 1."""
    f = _scan(d, _edges_h(c, k))
    cb = torch.flip(c, dims=[1])
    g = torch.flip(_scan(torch.flip(d, dims=[1]), _edges_h(cb, k)), dims=[1])
    return torch.minimum(d, torch.minimum(f, g))


def _sweep_rows(d, c):
    return _both_senses(d, c)


def _sweep_anti(d, c):
    """Both senses along the anti-diagonals (down-left). After the skew, an anti-diagonal is a column, so scan the transposed array."""
    H, W = d.shape
    ds, cs = _skew(d, BIG).T.contiguous(), _skew(c, BIG).T.contiguous()
    return _unskew(_both_senses(ds, cs, SQ2).T.contiguous(), H, W)


class _Family:
    """One family of lines (rows, columns, diagonals or anti-diagonals) in a domain where they are rows. The running sums of the edge costs
    are the same on every pass, so they are made once."""

    def __init__(self, c, kind):
        self.kind = kind
        self.H, self.W = c.shape
        k = 1.0 if kind in ("row", "col") else SQ2
        x = self.to(c, BIG)
        self.Sf = torch.cumsum(_edges_h(x, k), dim=1)
        self.Sb = torch.cumsum(_edges_h(torch.flip(x, dims=[1]), k), dim=1)

    def to(self, x, fill=BIG):
        if self.kind == "row":
            return x
        if self.kind == "col":
            return x.T.contiguous()
        if self.kind == "anti":
            return _skew(x, fill).T.contiguous()
        return _skew(torch.flip(x, dims=[1]), fill).T.contiguous()          # diag

    def back(self, y):
        if self.kind == "row":
            return y
        if self.kind == "col":
            return y.T.contiguous()
        z = _unskew(y.T.contiguous(), self.H, self.W)
        return z if self.kind == "anti" else torch.flip(z, dims=[1])

    def relax(self, d):
        x = self.to(d)
        f = self.Sf + torch.cummin(x - self.Sf, dim=1).values
        xr = torch.flip(x, dims=[1])
        g = torch.flip(self.Sb + torch.cummin(xr - self.Sb, dim=1).values, dims=[1])
        return torch.minimum(d, self.back(torch.minimum(f, g)))


def solve(cost: torch.Tensor, src_rc, max_passes: int = 300, rel_tol: float = 1e-4) -> torch.Tensor:
    """Least-cost distance (float64, on the device) from the cell src_rc to every cell. Cells that cannot be reached are > LIMIT.
    Stops when a pass changes no distance by more than rel_tol x the largest distance (the route found from it is re-measured exactly
    afterwards, so a small remaining error in the field only affects which of several near-equal routes is taken)."""
    c = torch.where(torch.isfinite(cost), cost, torch.full_like(cost, BIG)).to(torch.float64)
    H, W = c.shape
    fams = [_Family(c, k) for k in ("row", "col", "anti", "diag")]
    del c
    d = torch.full((H, W), BIG * 10.0, dtype=torch.float64, device=cost.device)
    d[src_rc] = 0.0
    for it in range(max_passes):
        prev = d.clone()
        for f in fams:
            d = f.relax(d)
        was, now = prev < LIMIT, d < LIMIT
        if bool((was == now).all()):
            moved = (prev - d)[was]
            if moved.numel() == 0 or float(moved.abs().max()) <= rel_tol * float(d[now].max()) + 1e-9:
                break
    return d


_N8 = [(-1, -1, SQ2), (-1, 0, 1.0), (-1, 1, SQ2), (0, -1, 1.0), (0, 1, 1.0), (1, -1, SQ2), (1, 0, 1.0), (1, 1, SQ2)]


def descend(d: np.ndarray, cost: np.ndarray, start_rc, max_steps: int = 2_000_000) -> list[tuple[int, int]]:
    """Walk from start_rc down the distance field d (distance TO the target at the cell where d == 0) to the target: the least-cost path."""
    H, W = d.shape
    r, c = start_rc
    path = [(r, c)]
    for _ in range(max_steps):
        if d[r, c] <= 0.0:
            break
        best, bn = d[r, c], None
        for dr, dc, k in _N8:
            rr, cc = r + dr, c + dc
            if 0 <= rr < H and 0 <= cc < W and d[rr, cc] < best:
                best, bn = d[rr, cc], (rr, cc)
        if bn is None:
            break
        r, c = bn
        path.append(bn)
    return path
