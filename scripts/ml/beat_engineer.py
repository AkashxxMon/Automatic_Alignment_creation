"""Step 6b of ml_from_landxml.md (goal B): search the gen_* weights for generated routes that cost less than the human route, under the exact
engine, without rule violations.

  .env/bin/python scripts/ml/beat_engineer.py --windows ~/MCA/data/train/windows --cache ~/MCA/data/train/dem_cache \
      --out scripts/ml/runs/B-v1 --init A-v2 --profile B-v1

Per window and candidate weights: the generator's base-preset route (raster search + IP optimisation, generate._route_gpu) is scored with
mca_engine.evaluate.evaluate_line (features, water, houses as in generation). Score = (cost + violation_cr x rule violations) / human cost,
plus a pull towards the human route (beta x mean distance in km) that falls to zero over the generations, so the search starts from buildable
routes and is then judged on cost alone. The human cost is the Step 2 baseline (same engine, same rates).
Cost is evaluate.py's cost only: DPR costs are not available, and what evaluate.py leaves out (NOT_INCLUDED) is not counted for either route.
"""
import argparse, json, math, sys, time
from pathlib import Path
import numpy as np
import torch
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import cma
from shapely.geometry import LineString
from mca_db.conn import connect
from mca_db import repository as repo
from mca_engine import generate as G
from mca_engine.evaluate import evaluate_line
from mca_engine.raster.dem import GridDEM
from mca_engine.raster.water import WaterMask
from mca_engine.runner import corridor_bbox, ensure_dem
from ingest.readers.geojson import project
from mca_ml.data import load_window, window_files
from mca_ml.planner import Task, LEARNED
from mca_ml.common import base_weights, clip_weights, save_profile, load_profile, Log
from mca_ml.planner import with_weights

ap = argparse.ArgumentParser()
ap.add_argument("--windows", required=True, type=Path)
ap.add_argument("--cache", required=True, type=Path, help="DEM / water cache of the preparation run")
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--init", default="A-v2")
ap.add_argument("--profile", default="B-v1")
ap.add_argument("--train", nargs="+", default=["P1", "P2"])
ap.add_argument("--test", nargs="+", default=["P3"])
ap.add_argument("--n-train", type=int, default=6)
ap.add_argument("--n-test", type=int, default=6)
ap.add_argument("--gens", type=int, default=8)
ap.add_argument("--pop", type=int, default=8)
ap.add_argument("--sigma", type=float, default=0.3)
ap.add_argument("--violation-cr", type=float, default=100.0, help="Cr added per rule violation (compliance first)")
ap.add_argument("--beta0", type=float, default=0.05, help="pull towards the human route at the start, per km of mean distance")
ap.add_argument("--seed", type=int, default=4)
ap.add_argument("--no-db", action="store_true")
a = ap.parse_args()
out = a.out.expanduser(); out.mkdir(parents=True, exist_ok=True)
log = Log(out / "log.txt")
rng = np.random.default_rng(a.seed)

conn = connect()
p, r = repo.load_params(conn), repo.load_rates(conn)
w_init = base_weights(p)
if a.init:
    prof = load_profile(conn, a.init)
    if prof:
        w_init.update(prof)
    else:
        log(f"profile {a.init} not found: starting from the database weights")
init_name = a.init if a.init and load_profile(conn, a.init) else None


class Env:
    """One window with everything the exact engine needs."""

    def __init__(self, f):
        self.task = Task(f)
        self.meta, A = load_window(f)
        m = self.meta
        self.A = A
        tf = self.task.tf
        self.dem = GridDEM(A["z"], tf.c, tf.f, m["res"], None, m["crs"])
        bbox = corridor_bbox([LineString([m["a"], m["b"]])], m["half_width_km"])
        _, wpath = ensure_dem(bbox, "copernicus", a.cache.expanduser(), 30.0)
        self.water = WaterMask.from_geotiff(str(wpath)) if wpath else None
        self.buildings = repo.load_building_grid(conn, tuple(bbox), p)
        conn.rollback()
        self.human_cr = m["baseline"].get("total_cr")
        self.human_viol = sum(v for k, v in m["baseline"].get("violation_kinds", {}).items() if k != "dem_gap")

    def route(self, pw):
        t, m, A = self.task, self.meta, self.A
        L = {k: A[k] for k in A if k not in ("corridor", "human_rc", "human_xy", "human_ch", "human_level", "human_ground")}
        L.update(tf=t.tf, shape=t.shape, base=m["base"], tier_w=t.tier if math.isfinite(t.tier) else None)
        prep = {"L": L, "corridor": A["corridor"], "res": t.res, "T": t.device_layers()}
        try:
            rt = G._route_gpu(prep, L, tuple(m["a_xy"]), tuple(m["b_xy"]), pw, G.PRESETS[0])
        except G.NoRoute:
            return None
        finally:
            del prep
            torch.cuda.empty_cache()
        return rt["line_m"]

    def score(self, w, beta):
        pw = with_weights(p, clip_weights(w))
        line = self.route(pw)
        if line is None:
            return {"score": 10.0, "no_route": True}
        feats = repo.load_features(conn, project(line, self.dem.crs, "EPSG:4326"), self.dem.crs)
        conn.rollback()
        sc = evaluate_line(self.task.wid, line, self.dem, feats, p, r, self.water, self.buildings)
        nv = sum(1 for v in sc.violations if v["kind"] != "dem_gap")
        # closeness to the human route: mean distance of the line to it (sampled every 100 m)
        pts = [line.interpolate(d) for d in np.arange(0, line.length, 100.0)]
        hum = LineString(self.A["human_xy"])
        dist_km = float(np.mean([hum.distance(q) for q in pts])) / 1000.0
        s = (sc.total_cr + a.violation_cr * nv) / self.human_cr + beta * dist_km
        return {"score": float(s), "total_cr": float(sc.total_cr), "violations": nv, "human_cr": self.human_cr,
                "human_violations": self.human_viol, "dist_km": dist_km, "length_km": sc.length_m / 1000.0}


def envs_for(routes, n):
    fs = [f for f in window_files(a.windows.expanduser()) if f.stem.split("_")[0] in routes]
    out_, order = [], rng.permutation(len(fs))
    for i in order:
        if len(out_) >= n:
            break
        m = json.load(open(fs[i].with_suffix(".json")))
        if not m.get("baseline", {}).get("total_cr"):
            continue
        e = Env(fs[i])
        if e.task.plan(with_weights(p, clip_weights(w_init))) is None:          # cut off whatever the weights: no use
            continue
        out_.append(e)
    return out_


train, test = envs_for(a.train, a.n_train), envs_for(a.test, a.n_test)
log(f"goal B on {[e.task.wid for e in train]}; test {[e.task.wid for e in test]}; start {init_name or 'database'}")


def weights(x):
    return clip_weights({k: w_init[k] * float(np.exp(v)) for k, v in zip(LEARNED, x)})


def run(envs, w, beta):
    rs = {}
    for e in envs:
        t0 = time.time()
        try:
            rs[e.task.wid] = e.score(w, beta)
        except Exception as ex:                                  # a candidate the engine cannot score is the worst candidate
            conn.rollback()
            rs[e.task.wid] = {"score": 10.0, "error": f"{type(ex).__name__}: {ex}"}
        log(f"     {e.task.wid}: {json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in rs[e.task.wid].items()})} ({time.time() - t0:.0f}s)")
    return float(np.mean([v["score"] for v in rs.values()])), rs


log("start weights on the training windows")
f_init, r_init = run(train, w_init, 0.0)
if all("error" in v for v in r_init.values()):
    sys.exit("every training window failed with the start weights: see the errors above")
es = cma.CMAEvolutionStrategy(np.zeros(len(LEARNED)), a.sigma, {"popsize": a.pop, "seed": a.seed, "verbose": -9, "bounds": [-3.0, 3.0]})
hist, best = [], (f_init, np.zeros(len(LEARNED)))
for g in range(a.gens):
    beta = a.beta0 * max(0.0, 1.0 - g / max(1, a.gens - 2))           # pull towards the human route fades out; last generations: cost only
    xs = es.ask()
    fs = []
    for j, x in enumerate(xs):
        log(f"gen {g + 1} candidate {j + 1}/{len(xs)} (beta {beta:.3f})")
        fs.append(run(train, weights(x), beta)[0])
    es.tell(xs, fs)
    i = int(np.argmin(fs))
    if beta == 0.0 and fs[i] < best[0]:
        best = (fs[i], np.array(xs[i]))
    hist.append({"gen": g, "beta": beta, "best": fs[i], "median": float(np.median(fs)), "x_best": list(map(float, xs[i]))})
    json.dump(hist, open(out / "history.json", "w"), indent=1)
    log(f"gen {g + 1}/{a.gens}: best score {fs[i]:.3f} (start weights {f_init:.3f}, 1.0 = human cost, no violations), median {np.median(fs):.3f}")

w_best = weights(best[1])
log("final: best weights vs start weights, training and test windows (cost only, beta 0)")
res = {}
for name, envs in (("train", train), ("test", test)):
    fi, ri = (f_init, r_init) if name == "train" else run(envs, w_init, 0.0)
    fb, rb = run(envs, w_best, 0.0)
    summ = lambda rr: {"score": float(np.mean([v["score"] for v in rr.values()])),
                       "cost_vs_human": float(np.mean([v["total_cr"] / v["human_cr"] for v in rr.values() if "total_cr" in v] or [np.nan])),
                       "violations": float(np.mean([v.get("violations", np.nan) for v in rr.values()])),
                       "human_violations": float(np.mean([v.get("human_violations", np.nan) for v in rr.values()])),
                       "compliant_share": float(np.mean([v.get("violations", 1) == 0 for v in rr.values()]))}
    res[name] = {"start": summ(ri), "learned": summ(rb), "per_window_start": ri, "per_window_learned": rb}
    log(f"  {name} start:   {res[name]['start']}")
    log(f"  {name} learned: {res[name]['learned']}")
res["weights"], res["init_weights"] = w_best, w_init
json.dump(res, open(out / "result.json", "w"), indent=1, default=float)
if not a.no_db and best[1].any():
    save_profile(conn, a.profile, "B", init_name, f"cmaes-exact-cost pop={a.pop} gens={a.gens} violation_cr={a.violation_cr}",
                 [e.task.wid for e in train], [e.task.wid for e in test],
                 {k: {kk: vv for kk, vv in v.items() if not kk.startswith("per_window")} for k, v in res.items() if k in ("train", "test")},
                 w_best, "Step 6b: generated base-preset route scored by evaluate.py vs the human route's cost")
    log(f"saved profile {a.profile}")
elif not best[1].any():
    log("no candidate beat the start weights on cost: no profile saved")
log("weights: " + ", ".join(f"{k} {w_init[k]:.3g} -> {w_best[k]:.3g}" for k in LEARNED))
