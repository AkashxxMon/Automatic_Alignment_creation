"""Step 3 of ml_from_landxml.md (goal A, first pass): CMA-ES search of the gen_* weights so the generator's route reproduces the human route.

  .env/bin/python scripts/ml/fit_weights.py --windows ~/MCA/data/train/windows --out scripts/ml/runs/A-v1 --profile A-v1

Search space: log(w / w_db) per learned weight (planner.LEARNED), starting at the database values. Each generation scores all candidates on
the same random batch of training windows (fair comparison, bounded time). Score = mean distance (m) between the planned and the human route.
At the end the best weights are measured on every training and test window, next to the database weights, and saved as a learned profile.
"""
import argparse, json, sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import cma
from mca_db.conn import connect
from mca_db import repository as repo
from mca_ml.planner import load_tasks, LEARNED
from mca_ml.common import base_weights, clip_weights, evaluate_weights, save_profile, subset, Log

ap = argparse.ArgumentParser()
ap.add_argument("--windows", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--profile", default="A-v1")
ap.add_argument("--train", nargs="+", default=["P1", "P2"])
ap.add_argument("--test", nargs="+", default=["P3"])
ap.add_argument("--gens", type=int, default=20)
ap.add_argument("--pop", type=int, default=10)
ap.add_argument("--batch", type=int, default=8)
ap.add_argument("--sigma", type=float, default=0.5, help="initial step in log-weight (0.5 = a factor of about 1.6)")
ap.add_argument("--seed", type=int, default=1)
ap.add_argument("--no-db", action="store_true", help="do not save the profile to the database")
a = ap.parse_args()
out = a.out.expanduser(); out.mkdir(parents=True, exist_ok=True)
log = Log(out / "log.txt")

conn = connect()
p = repo.load_params(conn)
w0 = base_weights(p)
train = load_tasks(a.windows.expanduser(), a.train)
test = load_tasks(a.windows.expanduser(), a.test)
log(f"{len(train)} training windows ({'+'.join(a.train)}), {len(test)} test windows ({'+'.join(a.test)}); start {w0}")
# whether a window has any route does not depend on the weights (lakes, no-go areas, the ground tier are fixed): check once, drop the cut-off ones
log("measuring the database weights on every window (baseline)")
db_train, db_test = evaluate_weights(train, p, w0, log), evaluate_weights(test, p, w0, log)
cut = sorted(k for d in (db_train, db_test) for k, m in d["per_window"].items() if m["mean_m"] >= 1e5)
train = [t for t in train if t.wid not in cut]
test = [t for t in test if t.wid not in cut]
log(f"no route at all (lake / no-go / ground tier block A-B): {cut}; kept {len(train)} train, {len(test)} test")
db_train, db_test = subset(db_train, [t.wid for t in train]), subset(db_test, [t.wid for t in test])
rng = np.random.default_rng(a.seed)


def weights(x):
    return clip_weights({k: w0[k] * float(np.exp(v)) for k, v in zip(LEARNED, x)})


es = cma.CMAEvolutionStrategy(np.zeros(len(LEARNED)), a.sigma, {"popsize": a.pop, "seed": a.seed, "verbose": -9, "bounds": [-3.0, 3.0]})
hist, best = [], (float("inf"), np.zeros(len(LEARNED)))
for g in range(a.gens):
    t0 = time.time()
    batch = [train[i] for i in rng.choice(len(train), size=min(a.batch, len(train)), replace=False)]
    xs = es.ask()
    xs_all = xs + [np.zeros(len(LEARNED))]                      # the database weights on the same batch, for reference
    fs = [evaluate_weights(batch, p, weights(x))["mean"]["mean_m"] for x in xs_all]
    es.tell(xs, fs[:-1])
    i = int(np.argmin(fs[:-1]))
    rel = fs[i] / fs[-1]
    if rel < best[0]:
        best = (rel, np.array(xs[i]))
    hist.append({"gen": g, "batch": [t.wid for t in batch], "best_m": fs[i], "db_m": fs[-1], "median_m": float(np.median(fs[:-1])),
                 "x_best": list(map(float, xs[i])), "sigma": float(es.sigma)})
    log(f"gen {g + 1}/{a.gens}: best {fs[i]:.0f} m vs database weights {fs[-1]:.0f} m on this batch ({rel:.2f}x), "
        f"median {np.median(fs[:-1]):.0f} m, sigma {es.sigma:.2f}, {time.time() - t0:.0f}s")
    json.dump(hist, open(out / "history.json", "w"), indent=1)

cands = {"cma_mean": np.asarray(es.result.xfavorite), "best_batch": best[1]}
log("measuring the candidates on every training window")
full = {n: evaluate_weights(train, p, weights(x)) for n, x in cands.items()}
full["database"] = db_train
for n, r in full.items():
    log(f"  train {n}: {r['mean']}")
pick = min(cands, key=lambda n: full[n]["mean"]["mean_m"])
w_best = weights(cands[pick])
test_db, test_best = db_test, evaluate_weights(test, p, w_best)
log(f"  test database: {test_db['mean']}")
log(f"  test {pick}:   {test_best['mean']}")
res = {"picked": pick, "no_route": cut, "weights": w_best, "database_weights": w0,
       "train": {"database": full["database"]["mean"], "learned": full[pick]["mean"]},
       "test": {"database": test_db["mean"], "learned": test_best["mean"]},
       "per_window": {"train": full[pick]["per_window"], "test": test_best["per_window"], "train_db": full["database"]["per_window"],
                      "test_db": test_db["per_window"]}}
json.dump(res, open(out / "result.json", "w"), indent=1, default=float)
if not a.no_db:
    save_profile(conn, a.profile, "A", None, f"cmaes pop={a.pop} gens={a.gens} batch={a.batch}", [t.wid for t in train], [t.wid for t in test],
                 {"train": res["train"], "test": res["test"]}, w_best, "Step 3: generator base-preset raster route vs human route, mean distance")
    log(f"saved profile {a.profile} to mca.learned_profile")
log(f"weights {pick}: " + ", ".join(f"{k} {w0[k]:g} -> {w_best[k]:.3g}" for k in LEARNED))
