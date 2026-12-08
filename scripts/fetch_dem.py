"""Download/clip a corridor DEM.   .env/bin/python scripts/fetch_dem.py --lines lines.geojson --out data/local/processed/dem/x.tif
   or  --bbox W S E N.   --buffer-km 5 (each side of the lines).  --source copernicus|srtm
Output is a UTM GeoTIFF that scripts/run_mode1.py reads directly."""
import argparse, math, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ingest.readers.dem_fetch import build_dem
from ingest.readers.geojson import read_lines

ap = argparse.ArgumentParser()
ap.add_argument("--lines"); ap.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
ap.add_argument("--buffer-km", type=float, default=5.0)
ap.add_argument("--source", default="copernicus", choices=["copernicus", "srtm"])
ap.add_argument("--res", type=float, default=30.0)
ap.add_argument("--out", required=True)
ap.add_argument("--water-out", help="also write the JRC water-extent mask for the same corridor")
a = ap.parse_args()
if a.bbox:
    w, s, e, n = a.bbox
else:
    b = [l.bounds for l in read_lines(a.lines, "EPSG:4326").values()]
    w, s, e, n = min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)
    lat = (s + n) / 2
    dlat, dlon = a.buffer_km / 111.0, a.buffer_km / (111.0 * math.cos(math.radians(lat)))
    w, s, e, n = w - dlon, s - dlat, e + dlon, n + dlat
Path(a.out).parent.mkdir(parents=True, exist_ok=True)
info = build_dem((w, s, e, n), a.out, a.source, a.res)
print(info)
if a.water_out:
    from ingest.readers.dem_fetch import build_water
    print(build_water((w, s, e, n), a.water_out))
