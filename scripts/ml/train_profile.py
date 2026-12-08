"""Step 5 of ml_from_landxml.md: learn the vertical profile (finished level) from the ground profile.

  .env/bin/python scripts/ml/train_profile.py --windows ~/MCA/data/train/windows --out scripts/ml/runs/profile

Data: every prepared window's human route, every 20 m: ground (from the DEM, a surface model: canopy and buildings included) and the
engineer's design level (LandXML). Model: a dilated 1D CNN that predicts (design level - smoothed ground) from (ground - smoothed ground);
the level is the smoothed ground plus the prediction. Split by package (default train P1+P2, test P3).
Compared on the test windows with: the smoothed ground itself, and the engine's grade-line DP (cost_surface.gradeline.fit_gradeline).
The model's output is a proposal: the rule checks (V1-V5) still apply to anything built from it.
"""
import argparse, json, sys, time
from pathlib import Path
import numpy as np
import torch
from torch import nn
from scipy.ndimage import gaussian_filter1d
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from mca_db.conn import connect
from mca_db import repository as repo
from mca_engine.cost_surface.gradeline import fit_gradeline
from mca_ml.common import Log
from mca_ml.data import window_files

ap = argparse.ArgumentParser()
ap.add_argument("--windows", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--train", nargs="+", default=["P1", "P2"])
ap.add_argument("--test", nargs="+", default=["P3"])
ap.add_argument("--smooth-m", type=float, default=2000.0)
ap.add_argument("--crop", type=int, default=512)
ap.add_argument("--steps", type=int, default=4000)
ap.add_argument("--seed", type=int, default=3)
a = ap.parse_args()
out = a.out.expanduser(); out.mkdir(parents=True, exist_ok=True)
log = Log(out / "log.txt")
torch.manual_seed(a.seed); rng = np.random.default_rng(a.seed)
dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
DS = 20.0


def fill(v):
    v = np.asarray(v, float)
    ok = np.isfinite(v)
    if ok.sum() < 2:
        return None
    return np.interp(np.arange(len(v)), np.flatnonzero(ok), v[ok])


seqs = {}
for f in window_files(a.windows.expanduser()):
    try:
        z = np.load(f)
        z["human_ground"]
    except Exception:                                   # a window still being written by an old preparation run
        continue
    g = fill(z["human_ground"])
    lev = np.asarray(z["human_level"], float)
    if g is None or np.isfinite(lev).sum() < 100:
        continue
    sm = gaussian_filter1d(g, a.smooth_m / DS / 2.0, mode="nearest")
    seqs[f.stem] = {"g": g, "sm": sm, "lev": lev, "route": f.stem.split("_")[0]}
tr = [k for k, s in seqs.items() if s["route"] in a.train]
te = [k for k, s in seqs.items() if s["route"] in a.test]
log(f"{len(tr)} train, {len(te)} test windows")
# robust scale of the inputs/targets
sc = float(np.nanstd(np.concatenate([seqs[k]["g"] - seqs[k]["sm"] for k in tr])))


class Net(nn.Module):
    def __init__(self, ch=64, dil=(1, 2, 4, 8, 16, 32, 64)):
        super().__init__()
        self.inp = nn.Conv1d(1, ch, 1)
        self.blocks = nn.ModuleList([nn.Sequential(nn.Conv1d(ch, ch, 3, padding=d, dilation=d), nn.GELU(), nn.Conv1d(ch, ch, 1)) for d in dil])
        self.outp = nn.Conv1d(ch, 1, 1)

    def forward(self, x):
        h = self.inp(x)
        for b in self.blocks:
            h = h + b(h)
        return self.outp(h)


net = Net().to(dev)
opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)
sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, a.steps)


def batch(keys, n=32):
    X, Y, M = [], [], []
    for _ in range(n):
        s = seqs[keys[rng.integers(len(keys))]]
        L = len(s["g"])
        i = rng.integers(0, max(1, L - a.crop))
        sl = slice(i, i + a.crop)
        x = (s["g"][sl] - s["sm"][sl]) / sc
        y = (s["lev"][sl] - s["sm"][sl]) / sc
        pad = a.crop - len(x)
        m = np.isfinite(y)
        X.append(np.pad(x, (0, pad))); Y.append(np.pad(np.nan_to_num(y), (0, pad))); M.append(np.pad(m, (0, pad)))
    t = lambda v: torch.tensor(np.array(v), dtype=torch.float32, device=dev)[:, None]
    return t(X), t(Y), t(M)


t0 = time.time()
for step in range(a.steps):
    X, Y, M = batch(tr)
    loss = (((net(X) - Y) ** 2) * M).sum() / M.sum()
    opt.zero_grad(); loss.backward(); opt.step(); sched.step()
    if (step + 1) % 500 == 0:
        log(f"step {step + 1}/{a.steps}: train mse {float(loss):.4f} ({time.time() - t0:.0f}s)")
torch.save({"state": net.state_dict(), "scale": sc, "smooth_m": a.smooth_m}, out / "model.pt")

conn = connect(); p, r = repo.load_params(conn), repo.load_rates(conn); conn.close()


def grade_excess(lev):
    """Share of 500 m stretches steeper than the ruling gradient (the DP never is; the human design may be at stations / on approved grades)."""
    k = int(round(p.pvi_spacing_m / DS))
    gr = np.abs(lev[k:] - lev[:-k]) / (k * DS)
    return float((gr > p.ruling_gradient + 1e-4).mean()) if len(gr) else float("nan")


rows = {}
net.eval()
for k in te:
    s = seqs[k]
    with torch.no_grad():
        x = torch.tensor((s["g"] - s["sm"]) / sc, dtype=torch.float32, device=dev)[None, None]
        pred = s["sm"] + net(x)[0, 0].cpu().numpy() * sc
    dp, _ = fit_gradeline(s["g"], DS, p, r)
    dpm, _ = fit_gradeline(pred, DS, p, r)          # ML proposes, rules decide: the engine's compliant grade line fitted to the model's level
    dpm = np.asarray(dpm)
    m = np.isfinite(s["lev"])
    rmse = lambda v: float(np.sqrt(np.mean((v[m] - s["lev"][m]) ** 2)))
    hgt = lambda v: float(np.mean(np.abs(v[m] - s["g"][m])))
    rows[k] = {"rmse_model_m": rmse(pred), "rmse_model_then_dp_m": rmse(dpm), "rmse_dp_m": rmse(np.asarray(dp)), "rmse_smooth_m": rmse(s["sm"]),
               "mean_height_human_m": hgt(s["lev"]), "mean_height_model_m": hgt(pred), "mean_height_dp_m": hgt(np.asarray(dp)),
               "steep_share_human": grade_excess(s["lev"]), "steep_share_model": grade_excess(pred), "steep_share_model_then_dp": grade_excess(dpm),
               "steep_share_dp": grade_excess(np.asarray(dp))}
    log(f"  {k}: RMSE model {rows[k]['rmse_model_m']:.2f} m, model+DP {rows[k]['rmse_model_then_dp_m']:.2f} m, DP {rows[k]['rmse_dp_m']:.2f} m, smoothed ground {rows[k]['rmse_smooth_m']:.2f} m")
mean = {c: float(np.mean([v[c] for v in rows.values()])) for c in next(iter(rows.values()))}
json.dump({"test_mean": mean, "per_window": rows, "train": tr, "test": te}, open(out / "result.json", "w"), indent=1)
log(f"test mean: {mean}")
