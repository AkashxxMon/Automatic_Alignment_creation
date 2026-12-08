"""Heading-aware least-cost search: the state is (cell, heading), and changing heading costs something, so straight track is preferred from the start
instead of being recovered from a staircase afterwards.

Eight headings (45 deg apart, in ring order E, SE, S, SW, W, NW, N, NE). d[h, r, c] is the cost of the cheapest path from the source that
ARRIVES at cell (r, c) travelling in heading h. Each pass does two things, both on whole arrays:
  1. turning: at every cell a path may change heading, at a price fixed + step x (45-degree steps turned);
  2. straight running: along every line of heading h, d[h, j] = S[j] + cummin(d[h, k] - S[k]), exact for any run length (the same line scan as
     gpu.field, but for ONE heading at a time, because a path that keeps its heading pays no turn).
Passes repeat until nothing changes. The paths have corners only where the cost made turning worth the price.
Headings are 45 deg apart, so the raw path is quantised to 45-degree directions; gpu.ips then turns it into intersection points at any angle.
"""
from __future__ import annotations
import numpy as np
import torch

from .field import BIG, LIMIT, SQ2, _Family

# (dr, dc, length of one step) per heading, ring order
DIRS = [(0, 1, 1.0), (1, 1, SQ2), (1, 0, 1.0), (1, -1, SQ2), (0, -1, 1.0), (-1, -1, SQ2), (-1, 0, 1.0), (-1, 1, SQ2)]
KINDS = ("row", "diag", "col", "anti")        # the families whose forward sense is heading 0, 1, 2, 3 (the backward sense is heading + 4)
BYTES_PER_CELL = 560.0                         # device memory per cell (d, the turn arrays, the running sums of the four families)


def _fwd(fam: _Family, x: torch.Tensor) -> torch.Tensor:
    y = fam.to(x)
    return fam.back(fam.Sf + torch.cummin(y - fam.Sf, dim=1).values)


def _bwd(fam: _Family, x: torch.Tensor) -> torch.Tensor:
    y = torch.flip(fam.to(x), dims=[1])
    return fam.back(torch.flip(fam.Sb + torch.cummin(y - fam.Sb, dim=1).values, dims=[1]))


def _turn(d: torch.Tensor, fixed: float, step: float) -> torch.Tensor:
    """Allow a heading change at every cell: u[h] = min(d[h], min over h' of d[h'] + fixed + step x ring distance(h', h))."""
    v = d.clone()
    for _ in range(2):
        for h in range(8):
            v[h] = torch.minimum(v[h], v[h - 1] + step)
        for h in range(7, -1, -1):
            v[h] = torch.minimum(v[h], v[(h + 1) % 8] + step)
    return torch.minimum(d, v + fixed)


def solve_h(cost: torch.Tensor, src_rc, turn_fixed: float, turn_step: float, max_passes: int = 250, rel_tol: float = 1e-4):
    """Heading-aware cost field from the cell src_rc. Returns (d [8, H, W] float64, the cost grid c as float64 with BIG for impassable cells).
    turn_fixed: price of any change of heading; turn_step: price per 45 degrees turned (both in cost units)."""
    c = torch.where(torch.isfinite(cost), cost, torch.full_like(cost, BIG)).to(torch.float64)
    H, W = c.shape
    fams = [_Family(c, k) for k in KINDS]
    d = torch.full((8, H, W), BIG * 10.0, dtype=torch.float64, device=cost.device)
    d[:, src_rc[0], src_rc[1]] = 0.0
    for _ in range(max_passes):
        u = _turn(d, turn_fixed, turn_step)
        moved, flipped, top = 0.0, False, 0.0
        for k, fam in enumerate(fams):
            for h, fn in ((k, _fwd), (k + 4, _bwd)):
                new = torch.minimum(u[h], fn(fam, u[h]))
                old = d[h]
                was, now = old < LIMIT, new < LIMIT
                if bool((was != now).any()):
                    flipped = True
                if bool(was.any()):
                    moved = max(moved, float((old - new)[was].max()))
                if bool(now.any()):
                    top = max(top, float(new[now].max()))
                d[h] = new
        del u
        if not flipped and moved <= rel_tol * top + 1e-9:
            break
    return d, c


def descend_h(d: np.ndarray, c: np.ndarray, start_rc, turn_fixed: float, turn_step: float, max_steps: int = 4_000_000):
    """Walk from start_rc back to the source along the field d (CPU arrays; c as returned by solve_h). Returns the cells visited (one per step).
    The predecessor of (cell, heading) is either the previous cell on the same heading or the same cell on another heading, whichever the
    field says it came from; going straight is preferred when both explain the value."""
    H, W = d.shape[1:]
    r, cc = start_rc
    h = int(np.argmin(d[:, r, cc]))
    path = [(r, cc)]
    for _ in range(max_steps):
        v = float(d[h, r, cc])
        if v <= 0.0:
            break
        dr, dc, k = DIRS[h]
        tol = 1e-7 * max(1.0, v) + 1e-9
        pr, pc = r - dr, cc - dc
        straight = None
        if 0 <= pr < H and 0 <= pc < W:
            straight = float(d[h, pr, pc]) + 0.5 * (float(c[r, cc]) + float(c[pr, pc])) * k
        turn = None
        for h2 in range(8):
            if h2 == h:
                continue
            ang = min((h2 - h) % 8, (h - h2) % 8)
            val = float(d[h2, r, cc]) + turn_fixed + turn_step * ang
            if turn is None or val < turn[0]:
                turn = (val, h2)
        if straight is not None and straight <= v + tol and (turn is None or straight <= turn[0] + tol):
            r, cc = pr, pc
            path.append((r, cc))
        elif turn is not None and turn[0] <= v + tol:
            h = turn[1]
        elif straight is not None and (turn is None or straight <= turn[0]):
            r, cc = pr, pc
            path.append((r, cc))
        elif turn is not None:
            h = turn[1]
        else:
            break
    return path


def corners(path) -> int:
    """Number of heading changes along a cell path."""
    if len(path) < 3:
        return 0
    p = np.asarray(path)
    dd = np.diff(p, axis=0)
    return int((np.abs(np.diff(dd, axis=0)).sum(axis=1) > 0).sum())
