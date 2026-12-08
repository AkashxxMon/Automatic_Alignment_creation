"""Horizontal-geometry fitting for a manual line.

Vertices of the drawn polyline are treated as Intersection Points (IPs). For each IP the
largest candidate radius whose tangent length fits is chosen.

Approximations (to be explained to teammates):
  * Tangent length T = (R + shift)*tan(D/2) + L/2, shift = L^2/(24R)  (cubic-parabola transition).
  * Tangent budget on a segment shared by two curves is split 50/50 after reserving
    min_straight (conservative; a smarter split could fit tighter curves).
  * Curve exists at every vertex with deflection >= min_deflection_deg.
  * Same rule (min straight) is used for reverse AND same-direction curves.
"""
from __future__ import annotations
import math
from dataclasses import dataclass
import numpy as np

from .curves import candidate_radii, curve_spec, r_min


@dataclass
class CurveFit:
    vertex: int
    chainage_ip: float
    deflection_deg: float
    R: float | None            # None -> no feasible radius
    transition: float | None    # None for a measured (dense) curve
    tangent: float | None
    curve_length: float | None  # TS to ST, ~ R*D + L (dense lines: length of the measured curve)
    ok: bool
    reason: str = ""

    @property
    def span(self) -> tuple[float, float] | None:
        if self.tangent is None:
            return None
        return self.chainage_ip - self.tangent, self.chainage_ip + self.tangent


def _bearing(p, q):
    return math.atan2(q[0] - p[0], q[1] - p[1])


def deflections(coords: np.ndarray) -> np.ndarray:
    """Absolute deflection angle (rad) at each interior vertex."""
    out = []
    for i in range(1, len(coords) - 1):
        d = _bearing(coords[i], coords[i + 1]) - _bearing(coords[i - 1], coords[i])
        d = (d + math.pi) % (2 * math.pi) - math.pi
        out.append(abs(d))
    return np.array(out)


def fit_curves(coords: np.ndarray, params) -> list[CurveFit]:
    """IP polyline: fit a circular curve + transitions at each vertex. Dense (digitised) polyline: measure the radius instead."""
    coords = np.asarray(coords, dtype=float)[:, :2]
    if is_dense(coords, params):
        return analyse_dense(coords, params)
    return _fit_ip(coords, params)


def _fit_ip(coords: np.ndarray, params) -> list[CurveFit]:
    seg = np.hypot(*np.diff(coords, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    defl = deflections(coords)
    V = params.design_speed_kmph
    is_curve = {i + 1: d >= math.radians(params.min_deflection_deg) for i, d in enumerate(defl)}
    radii = candidate_radii(V)
    fits: list[CurveFit] = []
    for i in range(1, len(coords) - 1):
        if not is_curve[i]:
            continue
        D = defl[i - 1]

        def avail(seg_len, neighbour):
            shared = neighbour in is_curve and is_curve[neighbour]
            return (seg_len - params.min_straight_m) / 2.0 if shared else seg_len

        a = min(avail(seg[i - 1], i - 1), avail(seg[i], i + 1))
        chosen = None
        pref = max([r_ for r_ in radii if r_ <= getattr(params, "preferred_radius_m", 1e9)] or [radii[0]])
        # the preferred radius where it fits; a larger one only if the deflection is too small for it; otherwise the largest smaller one that fits
        order = [pref] + sorted(r_ for r_ in radii if r_ > pref) + [r_ for r_ in radii if r_ < pref]
        for R in order:
            L = curve_spec(R, V).transition
            T = (R + L * L / (24.0 * R)) * math.tan(D / 2.0) + L / 2.0
            if T <= a and R * D >= L:
                chosen = (R, L, T)
                break
        if chosen is None:
            fits.append(CurveFit(i, cum[i], math.degrees(D), None, None, None, None, False,
                                 f"no radius >= R_min {r_min(V):g} m fits (tangent room {max(a,0):.0f} m)"))
        else:
            R, L, T = chosen
            fits.append(CurveFit(i, cum[i], math.degrees(D), R, L, T, R * D + L, True))
    return fits


# ============================================================================================================================
# Dense (digitised) alignments. A line surveyed or digitised as thousands of tiny segments already CONTAINS its curves, so
# there are no IPs to fit: the radius is measured along the line instead. A line whose median segment is shorter than
# DENSE_MEDIAN_M is treated this way; a hand-drawn / generated line (a few IPs) is fitted as above.
DENSE_MEDIAN_M = 60.0
DENSE_STEP_M = 10.0
DENSE_CHORD_M = 50.0         # heading is taken from chords of +/- this length (suppresses digitising jitter)
DENSE_WINDOW_M = 200.0       # curvature = heading change over this length
DENSE_R_CURVE = 6000.0       # stretches sharper than this count as curves
DENSE_MIN_RUN_M = 40.0
DENSE_RADIUS_TOL = 0.95      # a measured radius within 5% of R_min passes (the measurement itself is that noisy)


DENSE_MAYBE_M = 500.0        # between DENSE_MEDIAN_M and this, decide by trying the IP fit
DENSE_FAIL_SHARE = 0.4       # ... and calling the line digitised when more than this share of its vertices cannot hold an IP curve
DENSE_SMOOTH_DEG = 8.0       # ... but only if it is smooth: a digitised curve turns a few degrees per vertex. A line that turns more than this at its
                             # typical vertex (a generated route, a hand-drawn zig-zag) is a set of IPs and its curves must FIT, not be measured


def is_dense(coords: np.ndarray, params=None) -> bool:
    c = np.asarray(coords, dtype=float)[:, :2]
    if len(c) < 30:
        return False
    med = float(np.median(np.hypot(*np.diff(c, axis=0).T)))
    if med < DENSE_MEDIAN_M:
        return True
    if med < DENSE_MAYBE_M and params is not None:
        if math.degrees(float(np.median(deflections(c)))) >= DENSE_SMOOTH_DEG:
            return False
        fits = _fit_ip(c, params)
        return len(fits) >= 10 and sum(not f.ok for f in fits) / len(fits) > DENSE_FAIL_SHARE
    return False


def analyse_dense(coords: np.ndarray, params) -> list[CurveFit]:
    """Curves of a dense polyline from its measured curvature: one CurveFit per stretch of continuous turning."""
    xy = np.asarray(coords, dtype=float)[:, :2]
    seg = np.hypot(*np.diff(xy, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    keep = np.concatenate([[True], seg > 1e-6])                      # drop repeated points
    xy, cum = xy[keep], cum[keep]
    L = float(cum[-1])
    med = float(np.median(np.diff(cum)))
    chord, window = max(DENSE_CHORD_M, med), max(DENSE_WINDOW_M, 3.0 * med)         # long vertex spacing needs a longer baseline
    if L < 2 * chord + window:
        return []
    s = np.arange(0.0, L, DENSE_STEP_M)
    px, py = np.interp(s, cum, xy[:, 0]), np.interp(s, cum, xy[:, 1])
    h = int(round(chord / DENSE_STEP_M))
    w = int(round(window / DENSE_STEP_M / 2))
    n = len(s)
    ang = np.full(n, np.nan)
    i = np.arange(h, n - h)
    ang[i] = np.unwrap(np.arctan2(px[i + h] - px[i - h], py[i + h] - py[i - h]))      # bearing (clockwise from north)
    k = np.zeros(n)                                                   # signed curvature, 1/m
    j = np.arange(h + w, n - h - w)
    k[j] = (ang[j + w] - ang[j - w]) / (2 * w * DENSE_STEP_M)
    curved = np.abs(k) > 1.0 / DENSE_R_CURVE
    rmin = r_min(params.design_speed_kmph)
    fits: list[CurveFit] = []
    a = 0
    while a < n:
        if not curved[a]:
            a += 1
            continue
        b, sign = a, np.sign(k[a])
        while b + 1 < n and (curved[b + 1] or (b + 1 < n - 1 and curved[min(n - 1, b + 6):b + 8].any())) and np.sign(k[b + 1]) in (sign, 0):
            b += 1                                                    # tolerate a gap of a few samples inside one curve
        if (b - a + 1) * DENSE_STEP_M >= DENSE_MIN_RUN_M:
            kk = np.abs(k[a:b + 1])
            kk = kk[kk > 1.0 / DENSE_R_CURVE]
            R = float(1.0 / np.percentile(kk, 95)) if len(kk) else DENSE_R_CURVE      # sharpest part, not a single noisy sample
            length = float((b - a + 1) * DENSE_STEP_M)
            mid = float(s[(a + b) // 2])
            defl = abs(math.degrees(ang[min(b + w, n - 1)] - ang[max(a - w, 0)])) if not np.isnan(ang[min(b + w, n - 1)]) and not np.isnan(ang[max(a - w, 0)]) else float("nan")
            ok = R >= rmin * DENSE_RADIUS_TOL
            reason = "" if ok else f"measured radius about {R:,.0f} m is below R_min {rmin:,.0f} m (over {length:,.0f} m of the line)"
            fits.append(CurveFit(int(np.searchsorted(cum, mid)), mid, defl, R, None, length / 2.0, length, ok, reason))
        a = b + 1
    return fits


# ============================================================================================================================
# The designed (smooth) path of an IP polyline: tangent - transition - circular arc - transition - tangent at each fitted vertex.
def _curve_points(ts, phi0, sign, R, Ls, D, step=8.0):
    """Points from TS along transition (curvature 0 -> 1/R), arc, transition (1/R -> 0); heading phi0 = math angle of the tangent."""
    arc = max(R * D - Ls, 0.0)
    pts = [np.array(ts, dtype=float)]
    phi = phi0
    pos = pts[0].copy()

    def advance(length, k0, k1):
        nonlocal phi, pos
        n = max(1, int(math.ceil(length / step)))
        ds = length / n
        for i in range(n):
            ka, kb = k0 + (k1 - k0) * i / n, k0 + (k1 - k0) * (i + 1) / n
            km = (ka + kb) / 2.0
            phi_mid = phi + sign * km * ds / 2.0
            pos = pos + ds * np.array([math.cos(phi_mid), math.sin(phi_mid)])
            phi += sign * km * ds
            pts.append(pos.copy())

    advance(Ls, 0.0, 1.0 / R)
    if arc > 0:
        advance(arc, 1.0 / R, 1.0 / R)
    advance(Ls, 1.0 / R, 0.0)
    return np.array(pts)


def design_path(coords: np.ndarray, fits: list[CurveFit]):
    """Smooth path through an IP polyline using the fitted curves. Returns (path Nx2, {vertex: curve points TS..ST}).
    A vertex without a feasible curve stays a sharp corner (that is the violation the user is shown)."""
    c = np.asarray(coords, dtype=float)[:, :2]
    by_vertex = {f.vertex: f for f in fits if f.ok and f.tangent is not None and f.transition is not None}
    out = [c[0]]
    curves: dict[int, np.ndarray] = {}
    for i in range(1, len(c) - 1):
        f = by_vertex.get(i)
        if f is None:
            out.append(c[i])
            continue
        u_in = (c[i] - c[i - 1]) / np.hypot(*(c[i] - c[i - 1]))
        u_out = (c[i + 1] - c[i]) / np.hypot(*(c[i + 1] - c[i]))
        sign = 1.0 if (u_in[0] * u_out[1] - u_in[1] * u_out[0]) > 0 else -1.0          # left turn is positive
        D = math.radians(f.deflection_deg)
        ts = c[i] - f.tangent * u_in
        pts = _curve_points(ts, math.atan2(u_in[1], u_in[0]), sign, f.R, f.transition, D)
        # close the small numerical gap to the exact end of the curve on the outgoing tangent
        st = c[i] + f.tangent * u_out
        pts[-1] = st
        curves[i] = pts
        out.extend(pts)
    out.append(c[-1])
    return np.array(out), curves
