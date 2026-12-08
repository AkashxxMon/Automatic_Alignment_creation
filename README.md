# MCA: railway alignment tool

Scores, compares and generates railway alignments (the route on the map plus its vertical profile) by **cost in INR Crore** and by
**compliance with the design rules** (curves, gradients, vertical profile). All rates, rules and weights come from a PostGIS database, so
nothing is hard-coded in the engine.

## What it does

| Mode | Input | Output |
|---|---|---|
| **1. Score** | One or more hand-drawn lines | Cost per line (earthwork, bridges, tunnels, crossings), rule violations, ranking |
| **2. Generate** | Two points, A and B | Cheapest routes between them, with a cost surface, an optimised alignment and a grade line |
| **ML** | Engineers' LandXML routes | Learned generator weights (and a vertical-profile model) that make generated routes match, then beat, the engineers' |

## How it works, simply

1. **Features.** Rivers, roads, lakes, houses, land use and no-go areas are read from the database. A DEM (ground height) and a water mask are
   downloaded for the corridor once and cached.
2. **Cost surface.** Every map cell gets a price from slope, water, buildings, urban areas, tunnel and viaduct options and so on.
3. **Route.** The generator searches the cheapest path over that surface, then refines the bends (IP optimisation).
4. **Vertical profile.** A grade-line DP fits a finished level to the ground profile within the gradient rules.
5. **Evaluation.** The line is cut into structures (embankment, cutting, bridge, tunnel), curves and crossings are checked against the
   rules, and the total cost is computed.
6. **Ranking.** Alignments are compared by cost and violations, and results are saved to the database.

The prices that shape step 2 (the `gen_*` weights) are the part that is learned by the ML.

## Repository layout

```
config/        rates.json, params.json, lulc_weights.json, ... (seed values loaded into the database)
database/      PostGIS schemas (001-008), views, functions
src/
  mca_engine/  the engine: evaluate (cost + rules), generate (route search), cost_surface, rules, raster, gpu
  mca_db/      database access (parameters, rates, features, saved alignments)
  ingest/      readers for GeoJSON, DEM and water downloads, LandXML
  mca_ml/      shared code for the ML training
  common/      config and land-use helpers
scripts/       command-line tools (db_init, load_*_to_postgis, fetch_dem, landxml_to_routes, run_mode1, ...)
scripts/ml/    the ML training pipeline and its results (scripts/ml/runs)
web/           the web app: FastAPI backend + React/MapLibre frontend
docs/          architecture and data-source notes
tests/         unit and integration tests (kept local, not in git)
ml_from_landxml.md   the full ML design and results
```

## Setup

Needs Python (a virtualenv at `.env/`), PostgreSQL with PostGIS, and Node for the frontend. A GPU is used if present (CPU works).

```bash
# database connection: libpq service "mca" in ~/.pg_service.conf and ~/.pgpass (no credentials in the project)
.env/bin/python scripts/db_init.py        # create schema mca and seed rates/parameters (safe to re-run, never overwrites edited rows)
```

Load the reference data (features, LandXML routes) with `scripts/load_folder_to_postgis.py`, `scripts/load_parquet_to_postgis.py` and
`scripts/landxml_to_routes.py`.

## Run

**Web app (host it):**
```bash
web/build_frontend.sh      # once, and after frontend changes
web/run_backend.sh         # API + built frontend on http://127.0.0.1:8020  (HOST / PORT can be set)
web/status.sh              # is it running?   web/stop_backend.sh to stop
```
It listens on this machine only and has no sign-in yet, so do not expose it with `HOST=0.0.0.0` on a shared network.
More in [web/README.md](web/README.md).

**Score lines from the command line:**
```bash
.env/bin/python scripts/run_mode1.py --lines lines.geojson --dem dem_utm.tif --db --note "first test"
```

**Train the ML (optional):**
```bash
.env/bin/python scripts/ml/prepare_windows.py --samples ~/MCA/data/routes/samples.csv --out ~/MCA/data/train   # once
scripts/ml/run_all.sh                                                                                         # steps 3-6
```

## The ML pipeline in short

Learns only the ~10 `gen_*` cost weights, by running the real planner many times. It does not replace the engine or the rule checks.

| Step | Script | Result |
|---|---|---|
| 1-2 | `prepare_windows.py` | Engineers' routes cut into ~50 km windows, cost layers built, human route costed (baseline) |
| 3 | `fit_weights.py` | CMA-ES finds weights whose route is closest to the human route: profile **A-v1** |
| 4 | `train_irl.py` | Inverse RL makes the human route the cheapest alternative: profile **A-v2** |
| 5 | `train_profile.py` | 1D CNN predicts the finished road level from the ground (`scripts/ml/runs/profile/model.pt`) |
| 6 | `beat_engineer.py` | Weights tuned on real engine cost plus violations to beat the human route: profile **B-v1** |

Trained on routes P1+P2, tested on P3. On P3: A-v2 cut the mean distance to the human route from 2192 m to 1844 m; B-v1 gave routes at about
90% of the human cost with fewer violations (5.7 vs 7.0 per window).

Learned weights are stored as profiles in `mca.learned_profile` / `mca.params_learned` and never overwrite `mca.params`. The web app does
not select a profile yet; to use one, load its `gen_*` values as overrides on `Params` before generating (`load_profile` in
`src/mca_ml/common.py`, `with_weights` in `src/mca_ml/planner.py`).
