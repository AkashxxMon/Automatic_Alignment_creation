"""Join fragments of one alignment into a single line, by finding which end of which piece continues into which.

How the ends are matched (auto mode)
  * every piece has two ends; each end has an outward direction (taken ~20 m inside the piece, so jitter does not matter);
  * two ends are candidates when they are closer than `max_gap_m`. A candidate pair is scored by the gap and by how far the
    line would have to turn to go from one piece into the other (0 degrees = straight on). Pairs that would fold back
    (turn above `max_turn_deg`) are rejected. Ends that touch (<= snap_m) with the straightest continuation win, so at a
    junction of three pieces the through-line is chosen, and two parallel lines a few metres apart are not mixed up;
  * pairs are taken best first; an end is used once and a chain never closes on itself.
A touching pair is merged; a small gap is bridged by a straight connector and reported; if the pieces do not form one chain
nothing is joined and the error names the nearest gap. The report says what was attached to what: how many joints touch,
which were bridged, where the line turns sharply, where three or more pieces meet, and the two ends of the line.

Distances use a local metric approximation (lon/lat scaled to metres), so alignments of any length can be joined and the result
keeps the original lon/lat coordinates. `listed` mode joins in the given order instead (turning a piece round when that helps).
Pieces shorter than 0.5 m and exact duplicates are ignored (and counted).
"""
from __future__ import annotations
import math

import numpy as np
from pyproj import Geod
from scipy.spatial import cKDTree
from shapely.geometry import LineString

_GEOD = Geod(ellps="WGS84")
MAX_LISTED_ORDER = 100          # the report lists the fragment order only for small joins
HEAD_LEN_M = 20.0               # an end's direction is measured over this much of the piece
TURN_WEIGHT_M = 100.0           # a 90 degree turn counts like this many metres of gap when ranking candidate pairs
SHARP_TURN_DEG = 45.0           # joints turning more than this are listed in the report
MAX_REPORTED = 100


class JoinError(ValueError):
    pass


def _local_xy(arrs: list[np.ndarray]) -> list[np.ndarray]:
    lat0 = float(np.mean([a[:, 1].mean() for a in arrs]))
    kx, ky = 111320.0 * math.cos(math.radians(lat0)), 110540.0
    return [np.column_stack([a[:, 0] * kx, a[:, 1] * ky]) for a in arrs]


def _length_xy(a: np.ndarray) -> float:
    return float(np.hypot(*np.diff(a, axis=0).T).sum())


def _heading(a: np.ndarray, at_start: bool) -> np.ndarray:
    """Unit vector pointing OUT of the piece at its start or end, measured over about HEAD_LEN_M of the piece."""
    seg = np.hypot(*np.diff(a, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    L = cum[-1]
    d = min(HEAD_LEN_M, L / 2.0)
    if at_start:
        p = np.array([np.interp(d, cum, a[:, 0]), np.interp(d, cum, a[:, 1])])
        v = a[0] - p
    else:
        p = np.array([np.interp(L - d, cum, a[:, 0]), np.interp(L - d, cum, a[:, 1])])
        v = a[-1] - p
    n = float(np.hypot(*v))
    return v / n if n > 0 else np.array([1.0, 0.0])


def _turn_deg(out_a: np.ndarray, out_b: np.ndarray) -> float:
    """Turn needed to travel out of a piece by its end (heading out_a) and into the next piece at its end (outward heading out_b)."""
    c = float(np.clip(-np.dot(out_a, out_b), -1.0, 1.0))
    return math.degrees(math.acos(c))


def join_lines(lines: list[LineString], names: list[str] | None = None, *, order: str = "auto", max_gap_m: float = 300.0,
               snap_m: float = 1.0, reverse: bool = False, max_turn_deg: float = 120.0):
    """lines in lon/lat. Returns (LineString lon/lat, report). Raises JoinError."""
    n0 = len(lines)
    if n0 < 2:
        raise JoinError("choose at least two lines to join")
    if order not in ("auto", "listed"):
        raise JoinError("order must be 'auto' or 'listed'")
    names = names or [f"line {i + 1}" for i in range(n0)]
    ll = [np.asarray([c[:2] for c in l.coords], dtype=float) for l in lines]
    xy = _local_xy(ll)

    # drop degenerate fragments and exact duplicates (same points, either direction)
    keep, seen, n_degenerate, n_dup = [], set(), 0, 0
    for i, a in enumerate(xy):
        if len(a) < 2 or _length_xy(a) < 0.5:
            n_degenerate += 1
            continue
        k1 = tuple(np.round(ll[i], 6).ravel())
        k2 = tuple(np.round(ll[i][::-1], 6).ravel())
        if k1 in seen or k2 in seen:
            n_dup += 1
            continue
        seen.add(k1)
        keep.append(i)
    if len(keep) < 2:
        raise JoinError("fewer than two usable lines (the rest are empty or duplicates)")
    ids = keep
    F = [xy[i] for i in ids]
    n = len(F)
    head = [(_heading(a, True), _heading(a, False)) for a in F]          # outward heading at (start, end)

    if order == "listed":
        d_ends = [(float(np.hypot(*(F[0][e] - F[1][s]))), e, s) for e in (0, -1) for s in (0, -1)]
        _, e0, _ = min(d_ends, key=lambda t: t[0])
        chain = [(0, e0 == 0)]
        cur_end = F[0][0] if e0 == 0 else F[0][-1]
        for k in range(1, n):
            dd0, dd1 = float(np.hypot(*(cur_end - F[k][0]))), float(np.hypot(*(cur_end - F[k][-1])))
            rev = dd1 < dd0
            d = dd1 if rev else dd0
            if d > max_gap_m:
                raise JoinError(f"cannot join '{names[ids[k - 1]]}' and '{names[ids[k]]}': their ends are {d:,.0f} m apart "
                                f"(limit {max_gap_m:,.0f} m). Raise the gap limit if this is right.")
            chain.append((k, rev))
            cur_end = F[k][0] if rev else F[k][-1]
        pieces = [chain]
        link = None
    else:
        ends = np.empty((2 * n, 2))
        for i, a in enumerate(F):
            ends[2 * i], ends[2 * i + 1] = a[0], a[-1]
        tree = cKDTree(ends)
        pairs = tree.query_pairs(max_gap_m, output_type="ndarray")
        cand = []
        for i, j in (pairs if len(pairs) else []):
            fi, ei, fj, ej = int(i) // 2, int(i) % 2, int(j) // 2, int(j) % 2
            if fi == fj:                                                 # an end never joins its own piece
                continue
            d = float(np.hypot(*(ends[i] - ends[j])))
            turn = _turn_deg(head[fi][ei], head[fj][ej])                 # ei: 0 = start, 1 = end
            if turn > max_turn_deg:                                      # would fold back: not a continuation
                continue
            cand.append((d + TURN_WEIGHT_M * turn / 90.0, int(i), int(j)))
        cand.sort()
        link: list[list] = [[None, None] for _ in range(n)]
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for _, i, j in cand:
            fi, ei, fj, ej = i // 2, i % 2, j // 2, j % 2
            if link[fi][ei] is not None or link[fj][ej] is not None:
                continue
            ri, rj = find(fi), find(fj)
            if ri == rj:
                continue
            link[fi][ei], link[fj][ej] = (fj, ej), (fi, ei)
            parent[ri] = rj
        done, pieces = [False] * n, []
        for f in range(n):
            if done[f] or (link[f][0] is not None and link[f][1] is not None):
                continue
            e_in = 0 if link[f][0] is None else 1
            chain, cur, cur_in = [], f, e_in
            while cur is not None and not done[cur]:
                done[cur] = True
                chain.append((cur, cur_in == 1))                         # entered by its end: the piece runs reversed
                nxt = link[cur][1 - cur_in]
                cur, cur_in = (nxt if nxt else (None, None))
            pieces.append(chain)
        if len(pieces) > 1:
            free = []
            for pi, ch in enumerate(pieces):
                a_, b_ = ch[0], ch[-1]
                free.append((pi, F[a_[0]][-1] if a_[1] else F[a_[0]][0]))
                free.append((pi, F[b_[0]][0] if b_[1] else F[b_[0]][-1]))
            pts = np.array([p for _, p in free])
            owner = np.array([o for o, _ in free])
            t2 = cKDTree(pts)
            best = math.inf
            for i in range(len(pts)):
                dd, jj = t2.query(pts[i], k=min(len(pts), 6))
                for d_, j_ in zip(np.atleast_1d(dd), np.atleast_1d(jj)):
                    if owner[j_] != owner[i]:
                        best = min(best, float(d_))
                        break
            sizes = sorted((len(c) for c in pieces), reverse=True)
            raise JoinError(f"the lines form {len(pieces)} separate pieces (fragments per piece: {sizes[:6]}{'…' if len(sizes) > 6 else ''}); "
                            f"the nearest ends of two pieces are {best:,.0f} m apart (limit {max_gap_m:,.0f} m). "
                            f"Raise the gap limit if the gap is real, or leave out lines that belong to another alignment.")

    chain = pieces[0]
    if order == "auto" and len(chain) > 1 and ids[chain[0][0]] > ids[chain[-1][0]]:   # deterministic direction: start at the lower index
        chain = [(f, not r) for f, r in reversed(chain)]
    if reverse:
        chain = [(f, not r) for f, r in reversed(chain)]

    # ---- build the line and record every joint
    coords: list[tuple[float, float]] = []
    prev_xy = None
    joints = []                                                          # one per attachment
    for k, (f, rev) in enumerate(chain):
        a_ll = ll[ids[f]][::-1] if rev else ll[ids[f]]
        a_xy = F[f][::-1] if rev else F[f]
        if prev_xy is None:
            coords += [tuple(p) for p in a_ll]
        else:
            pf, prev_rev = chain[k - 1]
            exit_out = head[pf][0] if prev_rev else head[pf][1]          # outward heading at the exit end of the previous piece
            entry_out = head[f][1] if rev else head[f][0]                # outward heading at the entry end of this piece
            d = float(np.hypot(*(a_xy[0] - prev_xy)))
            joints.append({"at": [float(ll[ids[pf]][0 if prev_rev else -1][0]), float(ll[ids[pf]][0 if prev_rev else -1][1])],
                           "gap_m": round(d, 1), "turn_deg": round(_turn_deg(exit_out, entry_out), 1),
                           "between": [names[ids[pf]], names[ids[f]]]})
            coords += [tuple(p) for p in (a_ll[1:] if d <= snap_m else a_ll)]
        prev_xy = a_xy[-1]
    line = LineString(coords)

    gaps = [j for j in joints if j["gap_m"] > snap_m]
    turns = sorted((j for j in joints if j["turn_deg"] > SHARP_TURN_DEG), key=lambda j: -j["turn_deg"])
    # places where three or more piece ends coincide (a junction): the through-line was chosen, the rest is reported
    ends_xy = np.empty((2 * n, 2))
    for i, a in enumerate(F):
        ends_xy[2 * i], ends_xy[2 * i + 1] = a[0], a[-1]
    t3 = cKDTree(ends_xy)
    junctions, seen_j = [], set()
    for i in range(2 * n):
        near = t3.query_ball_point(ends_xy[i], snap_m)
        if len({q // 2 for q in near}) >= 3:
            key = (round(ends_xy[i][0] / 5), round(ends_xy[i][1] / 5))
            if key not in seen_j:
                seen_j.add(key)
                f, e = i // 2, i % 2
                junctions.append({"at": [float(ll[ids[f]][0 if e == 0 else -1][0]), float(ll[ids[f]][0 if e == 0 else -1][1])],
                                  "pieces": len({q // 2 for q in near})})
    first, last = chain[0], chain[-1]
    end_a = ll[ids[first[0]]][-1 if first[1] else 0]
    end_b = ll[ids[last[0]]][0 if last[1] else -1]
    total_gap = float(sum(g["gap_m"] for g in gaps))
    report = {
        "mode": order, "fragments": len(chain), "dropped": {"degenerate": n_degenerate, "duplicates": n_dup},
        "attachments": len(joints), "touching": len(joints) - len(gaps), "gap_count": len(gaps), "bridged_m": round(total_gap, 1),
        "gaps": gaps[:MAX_REPORTED], "max_turn_deg": round(max((j["turn_deg"] for j in joints), default=0.0), 1),
        "sharp_turns": turns[:MAX_REPORTED], "sharp_turn_count": len(turns),
        "junctions": junctions[:MAX_REPORTED], "junction_count": len(junctions),
        "ends": {"a": [float(end_a[0]), float(end_a[1])], "b": [float(end_b[0]), float(end_b[1])]},
        "length_m": round(float(_GEOD.geometry_length(line)), 1),
    }
    if len(chain) <= MAX_LISTED_ORDER:
        report["order"] = [{"name": names[ids[f]], "reversed": bool(r)} for f, r in chain]
    return line, report
