"""Shared helpers for the training scripts: weights, evaluation over windows, learned profiles in the database."""
from __future__ import annotations
import json
import math
import time

import numpy as np

from .planner import LEARNED, LOWER, with_weights


def base_weights(p) -> dict:
    return {k: float(getattr(p, k)) for k in LEARNED}


def clip_weights(w: dict) -> dict:
    return {k: max(LOWER.get(k, 1e-6), float(v)) for k, v in w.items()}


def evaluate_weights(tasks, p, w: dict, log=None) -> dict:
    """Plan every window with weights w; closeness to the human route per window and averaged."""
    pw = with_weights(p, clip_weights(w))
    per = {}
    for t in tasks:
        t0 = time.time()
        per[t.wid] = t.compare(t.plan(pw))
        if log:
            log(f"   {t.wid}: mean {per[t.wid]['mean_m']:.0f} m, within 250 m {per[t.wid]['within_250m']:.0%} ({time.time() - t0:.0f}s)")
    keys = ("mean_m", "hausdorff_m", "within_250m", "length_ratio")
    mean = {k: float(np.nanmean([m[k] for m in per.values()])) for k in keys}
    return {"mean": mean, "per_window": per}


def subset(result: dict, wids) -> dict:
    """An evaluate_weights result restricted to some windows (means recomputed)."""
    per = {k: v for k, v in result["per_window"].items() if k in set(wids)}
    keys = ("mean_m", "hausdorff_m", "within_250m", "length_ratio")
    return {"mean": {k: float(np.nanmean([m[k] for m in per.values()])) for k in keys}, "per_window": per}


def save_profile(conn, profile: str, goal: str, base_profile, method: str, train_routes, test_routes, metrics: dict, weights: dict, note=""):
    """Write a learned profile (gen_* keys only) to mca.learned_profile / mca.params_learned. Re-running replaces it.
    A connection the server dropped during a long run (idle for hours) is replaced by a new one for the write."""
    try:
        conn.rollback()
        conn.execute("SELECT 1")
    except Exception:
        from mca_db.conn import connect
        conn = connect()
    conn.execute("DELETE FROM mca.learned_profile WHERE profile = %s", (profile,))
    conn.execute("""INSERT INTO mca.learned_profile(profile, goal, base_profile, method, train_routes, test_routes, metrics, note)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)""",
                 (profile, goal, base_profile, method, list(train_routes), list(test_routes), json.dumps(metrics, default=float), note))
    for k, v in weights.items():
        conn.execute("INSERT INTO mca.params_learned(profile, key, value) VALUES (%s, %s, %s::jsonb)", (profile, k, json.dumps(float(v))))
    conn.commit()


def load_profile(conn, profile: str) -> dict:
    return {k: float(v) for k, v in conn.execute("SELECT key, value FROM mca.params_learned WHERE profile = %s", (profile,))}


class Log:
    def __init__(self, path):
        self.f = open(path, "a")

    def __call__(self, msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()
