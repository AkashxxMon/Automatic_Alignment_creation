"""Step 1 + Step 2 of ml_from_landxml.md: cut the human routes into windows, build each window's cost layers and run the exact engine on the
human route (baseline).   Run from the project root:

  .env/bin/python scripts/ml/prepare_windows.py --samples ~/MCA/data/routes/samples.csv --out ~/MCA/data/train [--only P1_00000] [--limit N]

Windows already prepared (<wid>.json present) are skipped, so the script can be stopped and restarted.
"""
import argparse, json, sys, time, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from mca_db.conn import connect
from mca_db import repository as repo
from mca_ml.data import read_samples, cut_windows, prepare_window

ap = argparse.ArgumentParser()
ap.add_argument("--samples", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--window-km", type=float, default=50.0)
ap.add_argument("--only", nargs="*")
ap.add_argument("--limit", type=int)
a = ap.parse_args()
out = a.out.expanduser()
(out / "windows").mkdir(parents=True, exist_ok=True)
cache = out / "dem_cache"

wins = cut_windows(read_samples(a.samples.expanduser()), a.window_km)
if a.only:
    wins = [w for w in wins if w.wid in a.only]
if a.limit:
    wins = wins[: a.limit]
print(f"{len(wins)} windows", flush=True)
conn = connect()
p, r = repo.load_params(conn), repo.load_rates(conn)
for i, w in enumerate(wins):
    j = out / "windows" / f"{w.wid}.json"
    if j.exists() and ((out / "windows" / f"{w.wid}.npz").exists() or "skipped" in json.load(open(j))):
        continue
    t = time.time()
    try:
        m = prepare_window(conn, w, p, r, cache, out / "windows")
        conn.rollback()
        if "skipped" in m:
            json.dump(m, open(out / "windows" / f"{w.wid}.json", "w"), indent=1)
            print(f"[{i + 1}/{len(wins)}] {w.wid} SKIPPED: {m['skipped']}", flush=True)
            continue
        b, hb = m["baseline"], m["human_blocked"]
        print(f"[{i + 1}/{len(wins)}] {w.wid} {time.time() - t:.0f}s grid {m['shape']} +/-{m['half_width_km']} km | human: "
              f"{b.get('total_cr', float('nan')):,.0f} Cr, {sum(b.get('violation_kinds', {}).values())} violations | "
              f"impassable cells on human path {hb['impassable_any']}/{hb['cells']} (nogo {hb['nogo']}, lake {hb['lake']}, tier {hb['above_tier']})",
              flush=True)
    except Exception as e:
        conn.rollback()
        print(f"[{i + 1}/{len(wins)}] {w.wid} FAILED after {time.time() - t:.0f}s: {type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
