"""Vector optimiser: the least-cost route as a short list of intersection points (IPs) that already respects the curve rules.

The raster route (from the distance field) is only used to say WHERE to look. Candidate IPs are laid along it every `step` metres, each with
a few lateral offsets. A dynamic programme over (previous IP, this IP) then picks the chain of IPs with the lowest total of
  - the cost surface integrated along every straight leg (a leg through an impassable cell is not allowed),
  - a price per IP and per radian of turning (fewer, gentler turns),
and only allows an IP whose curve fits: R_min * tan(deflection/2) + transition/2 must not exceed the room on either leg (half of the leg
less the minimum straight, as in rules.geometry). So the result is a vector line whose curves are valid by construction.
"""
from __future__ import annotations
import math
import numpy as np
import torch

from mca_engine.rules.curves import curve_spec, r_min
from .device import device

BLOCKED = 1.0e9
SOFT_BLOCK = 1.0e4


def resample(path_xy: np.ndarray, step: float) -> np.ndarray:
    seg = np.hypot(*np.diff(path_xy, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    n = max(3, int(round(cum[-1] / step)) + 1)
    s = np.linspace(0.0, cum[-1], n)
    return np.column_stack([np.interp(s, cum, path_xy[:, 0]), np.interp(s, cum, path_xy[:, 1])])


def _nodes(pts: np.ndarray, offsets: np.ndarray, smooth_pts: int = 3):
    """[M, O, 2] candidate IPs: the resampled route shifted sideways by each offset (ends stay exact)."""
    from scipy.ndimage import gaussian_filter1d
    sm = gaussian_filter1d(pts, smooth_pts, axis=0, mode="nearest")
    t = np.gradient(sm, axis=0)
    t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-9)[:, None]
    nrm = np.column_stack([-t[:, 1], t[:, 0]])
    X = pts[:, None, :] + offsets[None, :, None] * nrm[:, None, :]
    valid = np.ones((len(pts), len(offsets)), dtype=bool)
    valid[0, :] = False
    valid[-1, :] = False
    valid[0, np.argmin(np.abs(offsets))] = True
    valid[-1, np.argmin(np.abs(offsets))] = True
    z = int(np.argmin(np.abs(offsets)))
    X[0, :] = pts[0]
    X[-1, :] = pts[-1]
    return X, valid, z


def _edge_costs(X: torch.Tensor, valid: torch.Tensor, cost: torch.Tensor, tf, res: float, D: int, ns: int, soft: bool = False) -> torch.Tensor:
    """E[m, o, d, o2]: cost of the straight leg from candidate (m, o) to (m+d, o2); inf if it touches an impassable cell or is invalid."""
    M, O, _ = X.shape
    H, W = cost.shape
    dev = X.device
    E = torch.full((M, O, D, O), float("inf"), dtype=torch.float32, device=dev)
    t = torch.linspace(0.0, 1.0, ns, device=dev, dtype=torch.float32)
    sb = SOFT_BLOCK if soft else BLOCKED                  # soft: a blocked cell is very dear, not forbidden
    cf = torch.where(torch.isfinite(cost), cost, torch.full_like(cost, sb)).to(torch.float32)
    chunk = max(1, int(3.0e7 / (O * D * O * ns)))
    for m0 in range(0, M - 1, chunk):
        m1 = min(M - 1, m0 + chunk)
        ms = torch.arange(m0, m1, device=dev)
        for d in range(1, D + 1):
            ok = ms + d < M
            if not bool(ok.any()):
                break
            mm = ms[ok]
            a = X[mm][:, :, None, :]                                    # [n, O, 1, 2]
            b = X[mm + d][:, None, :, :]                                # [n, 1, O, 2]
            pts = a[..., None, :] + (b - a)[..., None, :] * t[None, None, None, :, None]       # [n, O, O, ns, 2]
            col = torch.floor((pts[..., 0] - tf.c) / tf.a).long()
            row = torch.floor((pts[..., 1] - tf.f) / tf.e).long()
            inside = (row >= 0) & (row < H) & (col >= 0) & (col < W)
            v = cf[row.clamp(0, H - 1), col.clamp(0, W - 1)]
            v = torch.where(inside, v, torch.full_like(v, sb))
            bad = (v >= sb * 0.5).any(dim=-1) & (not soft)
            length = torch.linalg.norm((b - a), dim=-1)                 # [n, O, O]
            e = v.mean(dim=-1) * length / res
            e = torch.where(bad, torch.full_like(e, float("inf")), e)
            e = torch.where(valid[mm][:, :, None] & valid[mm + d][:, None, :], e, torch.full_like(e, float("inf")))
            E[mm, :, d - 1, :] = e
    return E


def optimise_ips(path_xy: np.ndarray, cost: torch.Tensor, tf, res: float, p, step_m: float | None = None, offsets_m=None, max_leg_m: float = 3000.0,
                 ip_equiv_m: float | None = None, struct_dist: torch.Tensor | None = None, struct_extra: float = 50.0,
                 soft: bool = False) -> tuple[np.ndarray, dict]:
    """path_xy: the raster route as map coordinates (first = A, last = B). cost: the cost surface on the device (+inf = impassable).
    Returns (coords of the chosen IPs, info). Raises ValueError if no chain of valid IPs exists around the route."""
    dev = cost.device
    step = float(step_m or max(60.0, 8.0 * res))
    offs = np.array(offsets_m if offsets_m is not None else [0, -0.4, 0.4, -1.0, 1.0, -2.0, 2.0]) * (step if offsets_m is None else 1.0)
    pts = resample(np.asarray(path_xy, float), step)
    M, O = len(pts), len(offs)
    D = int(max(2, min(M - 1, round(max_leg_m / step))))
    X_np, valid_np, z = _nodes(pts, offs)
    X = torch.as_tensor(X_np, dtype=torch.float32, device=dev)
    valid = torch.as_tensor(valid_np, device=dev)
    # a cell-sized leg needs ~ one sample per half cell; legs are at most D*step long
    ns = int(min(400, max(8, math.ceil(D * step * 1.3 / res))))
    E = _edge_costs(X, valid, cost, tf, res, D, ns, soft)
    sd = None
    if struct_dist is not None:                                      # distance from each candidate IP to the nearest structure site
        Hh, Ww = struct_dist.shape
        col = torch.floor((X[..., 0] - tf.c) / tf.a).long().clamp(0, Ww - 1)
        row = torch.floor((X[..., 1] - tf.f) / tf.e).long().clamp(0, Hh - 1)
        sd = struct_dist[row, col]                                   # [M, O]

    V = p.design_speed_kmph
    Rm = r_min(V)
    Lt = curve_spec(Rm, V).transition
    shift = Rm + Lt * Lt / (24.0 * Rm)
    Rp = max(Rm, float(getattr(p, "preferred_radius_m", Rm)))                    # the radius the scorer uses where it fits: curves that cannot have it cost extra
    Lp = curve_spec(Rp, V).transition
    shift_p = Rp + Lp * Lp / (24.0 * Rp)
    fin = cost[torch.isfinite(cost)]
    cpm = float(fin.median()) / res                                      # cost per metre of ordinary ground
    ip_pen = cpm * float(ip_equiv_m if ip_equiv_m is not None else p.gen_ip_equiv_m)
    ang_pen = cpm * 300.0
    min_straight = float(p.min_straight_m)
    min_defl = math.radians(p.min_deflection_deg)

    INF = float("inf")
    G = torch.full((M, O, D, O), INF, dtype=torch.float32, device=dev)         # cost of the best chain ending with the leg (m-d, o2) -> (m, o)
    P = torch.zeros((M, O, D, O), dtype=torch.int32, device=dev)               # which (d, o1) leg came before that
    # first legs, from A
    for d in range(1, D + 1):
        if d < M:
            G[d, :, d - 1, z] = E[0, z, d - 1, :]
    ar = torch.arange(1, D + 1, device=dev)
    oo = torch.arange(O, device=dev)
    for m2 in range(1, M - 1):
        Fin = G[m2]                                                   # [o2, d, o1]  (o = this node, d, o1 = previous node's offset)
        if not bool(torch.isfinite(Fin).any()):
            continue
        dd = torch.arange(1, D + 1, device=dev)
        pm = (m2 - dd).clamp(min=0)
        prev = X[pm]                                                  # [d, o1, 2]
        pv_ok = (m2 - dd) >= 0
        nm = (m2 + dd).clamp(max=M - 1)
        nxt = X[nm]                                                   # [d', o3, 2]
        nx_ok = (m2 + dd) <= M - 1
        N = X[m2]                                                     # [o2, 2]
        v1 = N[:, None, None, :] - prev[None]                         # [o2, d, o1, 2]
        v2 = nxt[None] - N[:, None, None, :]                          # [o2, d', o3, 2]
        v1 = v1.reshape(O, D * O, 2)
        v2 = v2.reshape(O, D * O, 2)
        l1 = torch.linalg.norm(v1, dim=-1).clamp(min=1e-6)           # [o2, DO]
        l2 = torch.linalg.norm(v2, dim=-1).clamp(min=1e-6)
        cross = v1[:, :, None, 0] * v2[:, None, :, 1] - v1[:, :, None, 1] * v2[:, None, :, 0]
        dot = (v1[:, :, None, :] * v2[:, None, :, :]).sum(-1)
        th = torch.atan2(cross.abs(), dot)                            # [o2, DO, DO] deflection
        T = shift * torch.tan(th.clamp(max=math.radians(170.0)) / 2.0) + Lt / 2.0
        room = (torch.minimum(l1[:, :, None], l2[:, None, :]) - min_straight) / 2.0
        curve = th >= min_defl
        pen = torch.where(curve, ip_pen + ang_pen * th, torch.zeros_like(th))
        fits = (T <= room) & (th * Rm >= Lt)
        Tp = shift_p * torch.tan(th.clamp(max=math.radians(170.0)) / 2.0) + Lp / 2.0
        pen = pen + torch.where(curve & (Tp > room), cpm * 200.0, torch.zeros_like(th))         # no room for the preferred radius: a tighter curve, a little dearer
        if sd is not None:                                            # the curve (tangent point to tangent point) keeps clear of structures
            # The scorer (rules.geometry._fit_ip) takes the LARGEST radius whose tangent fits the room between the legs, so the real tangent can
            # be anywhere up to that room, not just T(R_min). An IP that sits near a structure therefore needs a short adjacent leg: the
            # shorter leg bounds the tangent, and the straight-line distance bounds the track distance to the structure.
            fits = fits & (torch.minimum(l1[:, :, None], l2[:, None, :]) <= (sd[m2] - struct_extra)[:, None, None])
        if soft:                                                      # a curve that does not fit is allowed, at a price that grows with how badly it misfits
            excess = (T - room).clamp(min=0.0)
            pen = pen + torch.where(curve & ~fits, cpm * (2000.0 + 20.0 * excess), torch.zeros_like(th))
            okk = torch.ones_like(fits)
        else:
            okk = (~curve) | fits
        tot = Fin.reshape(O, D * O)[:, :, None] + pen + E[m2].reshape(O, D * O)[:, None, :]
        tot = torch.where(okk, tot, torch.full_like(tot, INF))
        best, arg = tot.min(dim=1)                                    # over previous leg: [o2, d'*O+o3]
        best = best.reshape(O, D, O)                                  # [o2, d', o3]
        arg = arg.reshape(O, D, O).to(torch.int32)
        okd = nx_ok
        if not bool(okd.any()):
            continue
        sel = ar[okd]                                                 # d' values that stay inside the line
        mm = m2 + sel
        G[mm[:, None, None], oo[None, :, None], (sel - 1)[:, None, None], oo[None, None, :]] = best[:, okd, :].permute(1, 2, 0)
        P[mm[:, None, None], oo[None, :, None], (sel - 1)[:, None, None], oo[None, None, :]] = arg[:, okd, :].permute(1, 2, 0)
    last = G[M - 1, z]                                                # [d, o1]
    if not bool(torch.isfinite(last).any()):
        raise ValueError("no chain of valid intersection points joins A and B round this route")
    flat = int(torch.argmin(last.reshape(-1)))
    total = float(last.reshape(-1)[flat])
    d, o1 = flat // O + 1, flat % O
    m, o = M - 1, z
    chain = [(m, o)]
    Pc = P.cpu()
    while True:
        pm_, po = m - d, o1
        chain.append((pm_, po))
        if pm_ == 0:
            break
        idx = int(Pc[m, o, d - 1, o1])
        m, o = pm_, po
        d, o1 = idx // O + 1, idx % O
    chain.reverse()
    coords = np.array([X_np[mi, oi] for mi, oi in chain], dtype=float)
    keep = [0]
    for i in range(1, len(coords) - 1):                               # drop IPs that turn less than a curve needs
        a, b, c_ = coords[keep[-1]], coords[i], coords[i + 1]
        v1, v2 = b - a, c_ - b
        ang = abs(math.atan2(v1[0] * v2[1] - v1[1] * v2[0], float(v1 @ v2)))
        if ang >= min_defl:
            keep.append(i)
    keep.append(len(coords) - 1)
    return coords[keep], {"cost": total, "nodes": M, "offsets": O, "legs": D, "step_m": step}
