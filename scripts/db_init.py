"""Create/refresh the mca schema in the MCA database. Safe to re-run.

  .env/bin/python scripts/db_init.py            # apply SQL files + seed params/rates from /config
  .env/bin/python scripts/db_init.py --check    # only report what exists

Touches ONLY schema mca. osm_india is never modified. Connection: ~/.pg_service.conf [mca] + ~/.pgpass.
"""
import argparse, glob, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from mca_db.conn import connect

ap = argparse.ArgumentParser(); ap.add_argument("--check", action="store_true"); a = ap.parse_args()
with connect() as conn:
    if not a.check:
        for sub in ("schemas", "views", "functions"):
            for f in sorted(glob.glob(str(ROOT / "database/postgis" / sub / "*.sql"))):
                conn.execute(Path(f).read_text()); print("applied", Path(f).relative_to(ROOT))
        cfg = ROOT / "config"
        par = {k: v for k, v in json.load(open(cfg / "params.json")).items() if not k.startswith("_")}
        for k, v in par.items():
            conn.execute("INSERT INTO mca.params(key,value,status,note) VALUES (%s,%s::jsonb,'placeholder',NULL) ON CONFLICT DO NOTHING",
                         (k, json.dumps(v)))
        rt = {k: v for k, v in json.load(open(cfg / "rates.json")).items() if not k.startswith("_")}
        ht = {k: v for k, v in rt.pop("ht_crossing_each").items() if not k.startswith("_")}
        for k, v in rt.items():
            conn.execute("INSERT INTO mca.rates(key,value,unit,source) VALUES (%s,%s,'INR Cr','Unit Costs (DFC)') ON CONFLICT DO NOTHING", (k, v))
        for k, v in ht.items():
            conn.execute("INSERT INTO mca.ht_rates(kv,cost_cr) VALUES (%s,%s) ON CONFLICT DO NOTHING", (int(k), v))
        conn.execute("UPDATE mca.params SET value = to_jsonb(100.0::float8) "
                     "WHERE key = 'gen_corridor_max_km' AND status = 'placeholder' AND value = to_jsonb(30.0::float8)")   # old default; edited values are kept
        lw = {k: v for k, v in json.load(open(cfg / "lulc_weights.json")).items() if not k.startswith("_")}
        for k, v in lw.items():
            conn.execute("INSERT INTO mca.lulc_weight(key,rule,weight,status,note) VALUES (%s,%s,%s,'placeholder',%s) ON CONFLICT DO NOTHING",
                         (k, v["rule"], v["weight"], v.get("note")))
        conn.commit()
    for t in ("params", "rates", "ht_rates", "stream_class", "road_class", "ht_voltage_map", "constraint_class", "layer_catalog", "runs"):
        print(f"mca.{t}: {conn.execute(f'SELECT count(*) FROM mca.{t}').fetchone()[0]} rows")
