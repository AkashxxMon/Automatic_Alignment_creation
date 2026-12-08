"""Score and rank manual lines (Mode 1).   Run from the project root.

  File mode  (no database):
    .env/bin/python scripts/run_mode1.py --lines lines.geojson --dem dem_utm.tif --features feats.geojson
  Database mode (params/rates/features from the MCA database, results saved to mca.*):
    .env/bin/python scripts/run_mode1.py --lines lines.geojson --dem dem_utm.tif --db --note "first test"

Lines: GeoJSON LineStrings in EPSG:4326 (property 'name' = line name). DEM: GeoTIFF in a projected CRS (metres);
all geometry is projected into the DEM's CRS. Lines are processed one by one (no cross-line state).
"""
import argparse, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.config import load_params, load_rates
from ingest.readers.geojson import read_lines, read_features, project
from mca_engine.raster.dem import GridDEM
from mca_engine.evaluate import evaluate_line
from mca_engine.compare import rank_lines

ap = argparse.ArgumentParser()
ap.add_argument("--lines", required=True)
ap.add_argument("--dem", required=True)
ap.add_argument("--features", help="file mode: GeoJSON features (property 'kind'), in EPSG:4326")
ap.add_argument("--db", action="store_true", help="use the MCA database (params, rates, features, save results)")
ap.add_argument("--no-save", action="store_true", help="with --db: do not write results")
ap.add_argument("--water", help="JRC water-extent GeoTIFF from fetch_dem.py --water-out: river/lake widths are measured from it")
ap.add_argument("--note", default="")
ap.add_argument("--speed", type=float)
a = ap.parse_args()
ov = {"design_speed_kmph": a.speed} if a.speed else {}

dem = GridDEM.from_geotiff(a.dem)
from mca_engine.raster.water import WaterMask
water = WaterMask.from_geotiff(a.water) if a.water else None
lines_wgs = read_lines(a.lines, "EPSG:4326")
conn = None
if a.db:
    from mca_db.conn import connect
    from mca_db import repository as repo
    conn = connect()
    p, r = repo.load_params(conn, **ov), repo.load_rates(conn)
else:
    p, r = load_params(**ov), load_rates()
file_feats = read_features(a.features, dem.crs, "EPSG:4326") if a.features else []

res, social = [], {}
houses = None
if conn:
    from mca_engine.runner import corridor_bbox
    houses = repo.load_building_grid(conn, corridor_bbox(list(lines_wgs.values()), 3.0), p)
for name, lw in lines_wgs.items():
    lm = project(lw, "EPSG:4326", dem.crs)
    feats = repo.load_features(conn, lw, dem.crs) if conn else file_feats
    res.append(evaluate_line(name, lm, dem, feats, p, r, water, houses))
    if conn:
        social[name] = (res[-1].houses, None)
out = rank_lines(res)

for row in out["ranked"]:
    print(f"#{row['rank']} {row['line']}: {row['total_cr']:,.1f} Cr (+{row['delta_vs_best_cr']:,.1f}), {row['length_km']:.2f} km")
for x in out["non_compliant"]:
    print(f"NON-COMPLIANT {x.summary()}")
for x in res:
    for v in x.violations:
        print(f"   {x.line_id} - {v['kind']} @ ch {v['from']:.0f}: {v['detail']}")
    if x.cautions:
        agg = {}
        for c in x.cautions:                                  # lowest-priority layers (e.g. religious places) are listed last
            n, L, pr = agg.get(c["layer_key"], (0, 0.0, c.get("priority", 5))); agg[c["layer_key"]] = (n + 1, L + c["to"] - c["from"], pr)
        print(f"   {x.line_id} cautions (by priority): " + "; ".join(
            f"{k} x{n} ({L:.0f} m)" for k, (n, L, pr) in sorted(agg.items(), key=lambda kv: (kv[1][2], kv[0]))))
    htw = [c["weight"] for c in x.crossings if c.get("weight") is not None]
    if htw:
        print(f"   {x.line_id} HT crossings: {len(htw)}, voltage weight (min-max 0..1) sum {sum(htw):.2f}, max {max(htw):.2f}")
    if x.line_id in social:
        print(f"   {x.line_id} houses in the {p.corridor_width_m:g} m corridor: {x.houses:,} (R&R {x.cost.get('rr', 0):,.0f} Cr){f', {x.urban_m / 1000:.1f} km through towns' if x.urban_m else ''}")
print("Not included in cost:", ", ".join(res[0].not_included))
if conn and not a.no_save:
    rid = repo.save_run(conn, a.note, a.dem, p, r, lines_wgs, res, out, social)
    print(f"saved to mca.runs run_id={rid}")
