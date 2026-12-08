"""Step 0 of ml_from_landxml.md: LandXML alignment designs -> stitched routes, sampled every 20 m with the design level.   Run from the project root.

  .env/bin/python scripts/landxml_to_routes.py --src ~/MCA/data/landxml --out ~/MCA/data/routes

Writes to --out:
  routes.geojson    one LineString per route (= package), EPSG:4326, property 'name' (usable as run_mode1.py --lines)
  sections.geojson  the stitched route cut back into its source sections (overlaps removed), EPSG:4326
  samples.csv       route, section, chainage_m, lon, lat, epsg, x, y (UTM of that zone), design_level_m (empty = no profile there)
  qa.json           per-section element checks and per-joint agreement (offset / level difference where sections overlap)
Fails (exit 1) if a section's elements do not join up (QA limits below): that means a parsing error or a broken file.
"""
import argparse, csv, json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ingest.readers.landxml import read_folder, section_qa, routes_by_package

LIMITS = {"max_joint_gap_m": 0.05, "max_kink_deg": 0.5, "max_stretch_m": 0.05, "max_arc_centre_err_m": 0.05}
JOINT_WARN = {"offset_m": 0.5, "level_diff_m": 0.1}

ap = argparse.ArgumentParser()
ap.add_argument("--src", required=True, type=Path, help="folder with the LandXML files (searched recursively)")
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--spacing", type=float, default=20.0, help="sample spacing along the route (m); 20 = IRPWM gradient diagram")
a = ap.parse_args()
src, out = a.src.expanduser(), a.out.expanduser()
out.mkdir(parents=True, exist_ok=True)

secs = read_folder(src)
qa = [section_qa(s) for s in secs]
bad = [(q["file"], k, q[k]) for q in qa for k, lim in LIMITS.items() if abs(q[k]) > lim]
routes = routes_by_package(secs, a.spacing)


def line(lon, lat):
    return {"type": "LineString", "coordinates": [[round(float(x), 7), round(float(y), 7)] for x, y in zip(lon, lat)]}


feats_r, feats_s = [], []
for r in routes:
    feats_r.append({"type": "Feature", "geometry": line(r.lon, r.lat),
                    "properties": {"name": r.name, "ch_from": float(r.ch[0]), "ch_to": float(r.ch[-1]), "samples": int(len(r.ch))}})
    brk = np.flatnonzero(r.section[1:] != r.section[:-1]) + 1
    for i0, i1 in zip(np.r_[0, brk], np.r_[brk, len(r.ch)]):
        j1 = min(i1 + 1, len(r.ch))                                  # share the joint point so the pieces touch
        feats_s.append({"type": "Feature", "geometry": line(r.lon[i0:j1], r.lat[i0:j1]),
                        "properties": {"name": f"{r.name}:{r.section[i0]}", "route": r.name, "section": r.section[i0],
                                       "ch_from": float(r.ch[i0]), "ch_to": float(r.ch[j1 - 1])}})
for fn, fs in (("routes.geojson", feats_r), ("sections.geojson", feats_s)):
    json.dump({"type": "FeatureCollection", "features": fs}, open(out / fn, "w"))

with open(out / "samples.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["route", "section", "chainage_m", "lon", "lat", "epsg", "x", "y", "design_level_m"])
    for r in routes:
        for i in range(len(r.ch)):
            z = r.level[i]
            w.writerow([r.name, r.section[i], f"{r.ch[i]:.3f}", f"{r.lon[i]:.7f}", f"{r.lat[i]:.7f}", int(r.epsg[i]),
                        f"{r.x[i]:.3f}", f"{r.y[i]:.3f}", "" if np.isnan(z) else f"{z:.3f}"])

joints = [dict(j, route=r.name) for r in routes for j in r.joints]
json.dump({"sections": qa, "joints": joints, "limits": LIMITS, "failed": bad}, open(out / "qa.json", "w"), indent=1, default=float)

for r in routes:
    nl = int(np.isnan(r.level).sum())
    print(f"{r.name}: {(r.ch[-1] - r.ch[0]) / 1000:,.1f} km, {len(r.ch):,} samples, chainage {r.ch[0]:,.0f}..{r.ch[-1]:,.0f}"
          f"{f', {nl} samples without design level' if nl else ''}")
for j in joints:
    if j["kind"] == "gap":
        print(f"  GAP {j['route']} {j['from']} -> {j['to']}: {j['gap_m']:.1f} m")
    elif j["offset_m"] > JOINT_WARN["offset_m"] or (j["level_diff_m"] is not None and abs(j["level_diff_m"]) > JOINT_WARN["level_diff_m"]):
        dz = "" if j["level_diff_m"] is None else f", {j['level_diff_m']:.2f} m in level"
        print(f"  joint {j['route']} {j['from']} -> {j['to']} @ ch {j['cut']:,.0f}: sections disagree by {j['offset_m']:.2f} m in plan{dz}")
    elif j["level_diff_m"] is None and j["overlap_m"] > 1.0:
        print(f"  joint {j['route']} {j['from']} -> {j['to']} @ ch {j['cut']:,.0f}: no chainage with a profile in both sections")
print(f"{len(secs)} sections from {src}; outputs in {out}")
if bad:
    for b in bad:
        print("QA FAILED:", *b)
    sys.exit(1)
