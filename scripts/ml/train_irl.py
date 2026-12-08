"""Step 4 of ml_from_landxml.md (goal A, refined): inverse RL of the cell weights by max-margin planning (LEARCH).

  .env/bin/python scripts/ml/train_irl.py --windows ~/MCA/data/train/windows --out scripts/ml/runs/A-v2 --init A-v1 --profile A-v2

The cell weights (planner.CELL_WEIGHTS) are trainable; the path weights (IP and turn prices) stay at the --init profile's values.
Each step, on one training window:
  1. cost surface c(theta) = gpu.field.cost_tensor with the current weights (differentiable in them);
  2. loss-augmented plan: the generator's solver on c, made cheaper by --margin away from the human route (so the planner looks for the
     route the human did NOT take that the current weights like best);
  3. loss = [cost(human route) - cost(planned route)] / cost(human route): lowering it makes the human route the cheaper one.
The weights kept are those with the smallest mean distance to the human route on a fixed validation set of training windows.
"""
import argparse, json, sys, time
from pathlib import Path
import numpy as np
import torch
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from mca_db.conn import connect
from mca_db import repository as repo
from mca_ml.planner import load_tasks, Task, CELL_WEIGHTS, LOWER, with_weights
from mca_ml.common import base_weights, evaluate_weights, save_profile, load_profile, clip_weights, Log

ap = argparse.ArgumentParser()
ap.add_argument("--windows", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--init", default="A-v1", help="learned profile to start from ('' = database weights)")
ap.add_argument("--profile", default="A-v2")
ap.add_argument("--train", nargs="+", default=["P1", "P2"])
ap.add_argument("--test", nargs="+", default=["P3"])
ap.add_argument("--epochs", type=int, default=3)
ap.add_argument("--lr", type=float, default=0.05)
ap.add_argument("--margin", type=float, default=0.3, help="share by which cells away from the human route are made cheaper when planning")
ap.add_argument("--val", type=int, default=10, help="training windows used to choose the best weights")
ap.add_argument("--eval-every", type=int, default=15)
ap.add_argument("--seed", type=int, default=2)
ap.add_argument("--no-db", action="store_true")
a = ap.parse_args()
out = a.out.expanduser(); out.mkdir(parents=True, exist_ok=True)
log = Log(out / "log.txt")
torch.manual_seed(a.seed); rng = np.random.default_rng(a.seed)

conn = connect()
p = repo.load_params(conn)
w_init = base_weights(p)
if a.init:
    prof = load_profile(conn, a.init)
    if not prof:
        sys.exit(f"profile {a.init} not found in mca.params_learned")
    w_init.update(prof)
train = load_tasks(a.windows.expanduser(), a.train)
test = load_tasks(a.windows.expanduser(), a.test)
log(f"{len(train)} train, {len(test)} test windows; start from {a.init or 'database'}: {w_init}")

# windows with no route at all cannot teach anything (and cannot be scored): drop them, as in Step 3
pw = with_weights(p, clip_weights(w_init))
cut = [t.wid for t in train + test if t.plan(pw) is None]
train = [t for t in train if t.wid not in cut]; test = [t for t in test if t.wid not in cut]
log(f"no route at all: {cut}; kept {len(train)} train, {len(test)} test")
val = [train[i] for i in rng.choice(len(train), size=min(a.val, len(train)), replace=False)]

dev = train[0].dev
theta = torch.zeros(len(CELL_WEIGHTS), device=dev, requires_grad=True)
w0 = torch.tensor([w_init[k] for k in CELL_WEIGHTS], device=dev)
lo = torch.tensor([LOWER.get(k, 1e-3) for k in CELL_WEIGHTS], device=dev)
opt = torch.optim.Adam([theta], lr=a.lr)


def current(th):
    w = torch.maximum(w0 * torch.exp(th), lo)
    return {k: w[i] for i, k in enumerate(CELL_WEIGHTS)}


def as_floats(th):
    d = dict(w_init)
    d.update({k: float(v) for k, v in current(th.detach()).items()})
    return d


val0 = evaluate_weights(val, p, w_init)["mean"]
best = (val0["mean_m"], theta.detach().clone())
hist = [{"step": 0, "val": val0}]
log(f"validation at start: {val0}")
step = 0
for ep in range(a.epochs):
    order = rng.permutation(len(train))
    for i in order:
        t = train[i]
        t0 = time.time()
        pt = with_weights(p, {**w_init, **current(theta)})
        c = t.cost(pt)
        far = torch.as_tensor(t.human_edt > 2.0 * t.res, device=dev)
        c_aug = c.detach() * torch.where(far, 1.0 - a.margin, 1.0)
        planned = t.plan(pt, cost=c_aug)
        if planned is None:
            continue
        ch = Task.path_cost(c, t.human_rc)
        loss = (ch - Task.path_cost(c, planned)) / ch.detach()
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_([theta], 1.0)
        opt.step()
        with torch.no_grad():
            theta.clamp_(-3.0, 3.0)
        step += 1
        del c, c_aug, far
        log(f"ep {ep + 1} step {step} {t.wid}: loss {float(loss):+.4f} ({time.time() - t0:.0f}s)")
        if step % a.eval_every == 0:
            v = evaluate_weights(val, p, as_floats(theta))["mean"]
            hist.append({"step": step, "val": v, "weights": as_floats(theta)})
            json.dump(hist, open(out / "history.json", "w"), indent=1, default=float)
            log(f"validation at step {step}: {v['mean_m']:.0f} m (best {best[0]:.0f}), within 250 m {v['within_250m']:.0%}")
            if v["mean_m"] < best[0]:
                best = (v["mean_m"], theta.detach().clone())

w_best = as_floats(best[1])
log(f"best validation {best[0]:.0f} m; measuring on every window")
tr_init, tr_best = evaluate_weights(train, p, w_init), evaluate_weights(train, p, w_best)
te_init, te_best = evaluate_weights(test, p, w_init), evaluate_weights(test, p, w_best)
db = base_weights(p)
tr_db, te_db = evaluate_weights(train, p, db), evaluate_weights(test, p, db)
res = {"no_route": cut, "weights": w_best, "init_weights": w_init,
       "train": {"database": tr_db["mean"], "init": tr_init["mean"], "learned": tr_best["mean"]},
       "test": {"database": te_db["mean"], "init": te_init["mean"], "learned": te_best["mean"]},
       "per_window": {"train": tr_best["per_window"], "test": te_best["per_window"], "test_db": te_db["per_window"]}}
json.dump(res, open(out / "result.json", "w"), indent=1, default=float)
for split in ("train", "test"):
    for n, m in res[split].items():
        log(f"  {split} {n}: mean {m['mean_m']:.0f} m, within 250 m {m['within_250m']:.0%}, Hausdorff {m['hausdorff_m']:.0f} m")
if not a.no_db:
    save_profile(conn, a.profile, "A", a.init or None, f"irl-maxmargin epochs={a.epochs} lr={a.lr} margin={a.margin}",
                 [t.wid for t in train], [t.wid for t in test], {"train": res["train"], "test": res["test"]}, w_best,
                 "Step 4: inverse RL (max-margin planning) of the cell weights; path weights from the init profile")
    log(f"saved profile {a.profile}")
log("weights: " + ", ".join(f"{k} {w_init[k]:.3g} -> {w_best[k]:.3g}" for k in CELL_WEIGHTS))
