"""Rank several evaluated lines.

Compliant lines are ranked by total cost (shorter length breaks ties).
Non-compliant lines are NOT dropped: they are returned separately, also ordered by cost,
together with their violations (open decision: whether to rank them).
"""
from __future__ import annotations


def rank_lines(results: list):
    key = lambda r: (round(r.total_cr, 6), r.length_m)
    ok = sorted((r for r in results if r.compliant), key=key)
    bad = sorted((r for r in results if not r.compliant), key=key)
    best = ok[0].total_cr if ok else None
    rows = [{"rank": i + 1, "line": r.line_id, "total_cr": r.total_cr,
             "delta_vs_best_cr": r.total_cr - best, "length_km": r.length_m / 1000.0}
            for i, r in enumerate(ok)]
    return {"ranked": rows, "non_compliant": bad, "ok_results": ok}
