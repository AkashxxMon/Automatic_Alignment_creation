# Learning alignment design from LandXML (ML instead of hand-set rules)

Written for: the MCA project team (engineers and developers who know the rule-based engine).

Status: **Step 0 implemented (2026-12-04); the rest is plan.** It describes how to use the DFCC LandXML designs to learn the route generator's search weights (`gen_*`).

### Decisions (2026-12-04)

- **Goal order:** first reproduce the engineer (goal A), then beat the engineer on cost while staying compliant (goal B).
- **Fixed, never learned:** all engineering parameters, rates, LULC weights and the rules in the code (IRPWM checks, `rules/`, `vertical_rules.md`). They are treated as confirmed.
- **Learned:** only the generator's search weights, the `gen_*` keys in `mca.params`. Learned values are stored as a separate *learned profile* in the database (`mca.learned_profile` + `mca.params_learned`, schema `database/postgis/schemas/008_learned_params.sql`) and never overwrite `mca.params`. A run uses a profile's values as overrides on top of `mca.params`.
- **No DPR cost:** DPR cost figures are not available, so cost is judged only by `evaluate.py` (see section 5).
- **Deferred:** Step 6 (imitation / reinforcement learning of the horizontal geometry).

Note: `mca.params` still marks 91 of 95 keys `placeholder` (4 `confirmed`). The `status` column should be brought in line with this decision.

## 1. What we have

Source: `Downloads/sample_DFCC/LandXML files` (3 packages, 40 LandXML files, ~3.5 MB, plus bridge and tunnel lists as Excel).

| Content | Amount | Use |
|---|---|---|
| Alignments (horizontal geometry) | 40 | Lines, spirals, arcs: the human route |
| Tangents / spirals / circular arcs | ~1,290 / ~2,490 / ~1,250 | Radius, spiral length, straight length distributions |
| Profiles (finished grade line) | 40 | PVI levels vs chainage |
| PVIs / parabolic vertical curves | ~1,840 / ~1,730 | Grade-line habits |
| Bridge and tunnel lists (xlsx) | 5 files | Where the engineer used structures |

What the files do **not** contain: ground terrain, cost, rejected alternatives, or the design rules. The terrain (DEM, water mask), feature layers (roads, HT lines, buildings, forest) and unit costs must come from the existing pipeline (`scripts/fetch_dem.py`, PostGIS, `config/rates.json`).

The files are in UTM zones 43, 44 and 45 (EPSG 32643 to 32645). Chainage can start negative (`staStart`) and a route is split over several files (for example `1A`, `1B`, `1C`), so sections must be stitched.

## 2. Goals (decided: A, then B)

- **A. Reproduce the engineer:** the generator, given the human route's end points, outputs a route close to the human design. Done when held-out routes meet the closeness targets in section 4.
- **B. Beat the engineer on cost while staying compliant:** start from the goal-A weights, then search for weights whose routes cost less than the human route according to `evaluate.py`, with no rule violations. The human route becomes the reference to beat.

## 3. Step by step

### Step 0. Parse LandXML into plain data
- New module `src/ingest/readers/landxml.py`.
- For each `Alignment` read `CoordGeom` (`Line`, `Spiral`, `Curve`, with `Start`, `End`, `PI`, `radius`, `length`, `rot`). Note that LandXML coordinates are **northing then easting** (as in the sample: `2506551 786255`), not x then y.
- Discretise to a polyline (every 20 m, matching `sample_spacing_m`) and reproject to the project CRS.
- For each `Profile/ProfAlign` read `PVI` (station, level) and `ParaCurve` (length) and build the finished level every 20 m.
- Stitch files of the same route by chainage. Output: one GeoJSON line plus a table of `(chainage, x, y, design_level)` per route.

**Done.** Reader `src/ingest/readers/landxml.py`, script `scripts/landxml_to_routes.py`, tests `tests/unit/test_landxml.py`.
Run: `.env/bin/python scripts/landxml_to_routes.py --src ~/MCA/data/landxml --out ~/MCA/data/routes`. The files are kept outside the repository (client designs).

What the data turned out to be:
- **Three continuous routes, one per package**, with one chainage across UTM zones: P1 1,080 km (zones 45 then 44), P2 1,953 km (43, 44, 45; already merged per zone), P3 935 km (43 then 44). About 3,970 km in all, 198,000 samples at 20 m.
- Neighbouring sections overlap by 0.07 to 4 km. They are cut inside the overlap, where both have a profile.
- All 40 files join up: element end points meet exactly, heading jumps are at most 0.025 deg, arcs lie on their centres. One file (`P1 1C`) has no CRS; its zone is taken from its folder (45Z).
- Points to check with the designers: P1 3c/4A profiles differ by 1.16 m at the cut (ch 465,145); P3 5b/6A plans differ by 1.9 m at the cut (ch 666,164); P2 43Z/44Z share no profiled chainage (16 samples without level); the P3 profile ends 450 m before the geometry (22 samples without level).

### Step 1. Build the dataset
- For each route, fetch DEM, water mask and feature layers for a corridor (use `gen_band_km`-style buffers).
- Attach per-sample ground level, so `fill/cut = design_level - ground`.
- Mark structures from the Excel lists (bridge, tunnel) and match them to chainage.
- Keep the provenance: package, section, source file.

### Step 2. Baseline: run the existing engine on the human routes
- Use `scripts/run_mode1.py` / `evaluate.py` on each real alignment.
- Record cost and rule violations of each human design. This cost is the figure goal B must beat.
- The engineering parameters are fixed, so violations are not used to change them. Each one is either a deliberate design exception or a mismatch between the data and the code (CRS, chainage, missing structure, bug), and is reported for review.
- Also run the current generator from the same A to B: its distance from the human route is the baseline for goal A.

### Step 3. Fit the generator weights to the engineer (goal A, first pass)
- Report statistics of the designs (radius, spiral and straight lengths, grades, PVI spacing, fill and cut heights) against the fixed parameters, as a check only. They do not change those parameters.
- Tune the `gen_*` weights so that generating A to B reproduces the human route. Derivative-free search (CMA-ES or Bayesian optimisation), score = Fréchet distance plus overlap (section 4), averaged over the training routes.
- This step also covers the weights that act on the path rather than on cells (`gen_ip_equiv_m`, `gen_turn_rad_equiv_m`, `gen_straighten_slack`, `gen_smooth_slack`).
- Save the result as learned profile `A-v1`.

### Step 4. Learn the cell weights by inverse RL (goal A, refined)
- Same cost formula as `gpu/field.cost_tensor`; the cell weights (`gen_slope_weight`, `gen_water_mult`, `gen_tunnel_mult`, `gen_house_mult`, `gen_urban_mult`, `gen_caution_mult`, `gen_valley_viaduct_mult`, ...) become trainable tensors. The layer inputs, `nogo`, `lake` and the corridor stay as they are.
- Each iteration: build the surface, run the existing solver to get the cheapest path, and minimise *cost(human path) - cost(planned path) + margin* (max-margin planning / LEARCH). The solver needs no gradient: with both paths fixed, the loss is differentiable in the weights through `cost_tensor` (torch autograd).
- Start from Step 3's weights. Output: learned profile `A-v2`, still a short, explainable list of weights.
- A small CNN residual on top of the formula is a later option, only if the weights alone cannot reproduce the routes.

### Step 5. Learned vertical profile
- Input: ground profile every 20 m, crossings, structures, curve radii. Output: design level or PVIs.
- Model: 1D CNN or sequence model, or gradient boosting on windowed features.
- Training data is plentiful (about 3,970 km at 20 m spacing).
- Use it to warm-start or replace the DP grade line (`cost_surface/gradeline.py`). The rule check (V1 to V5 in `vertical_rules.md`) still filters the output.

### Step 6. Imitation / RL of the horizontal geometry (deferred)
- Sequence model or RL agent that chooses the next IP and radius, for the rules a cell cost cannot express (radius, straights, structures on straights).
- Deferred by decision; revisit after goal B.

### Step 6b. Beat the engineer (goal B)
- Start from learned profile `A-v2`. Search the `gen_*` weights again (CMA-ES), now with score = `evaluate.py` total cost of the generated route, rejecting any candidate with a rule violation.
- Keep a closeness term to the human route at first and relax it step by step, so the routes stay buildable rather than exploiting gaps in the cost model.
- Report per route: human cost vs generated cost, and where the saving comes from. Output: learned profile `B-v1`.

### Step 7. Hybrid use (recommended end state)
ML proposes, the exact rule engine decides:

1. ML (learned surface, profile model) proposes candidates.
2. `evaluate.py` scores every candidate exactly (cost plus rule violations).
3. `compare.py` ranks compliant lines by cost.

This keeps IRPWM compliance guaranteed by rules, not by the model.

## 4. Evaluation

Split by **section or package**, never randomly. Neighbouring chainages are nearly identical and would leak. Example: train on Packages 1 and 2, test on Package 3, and rotate.

Metrics per held-out route:

| Metric | Meaning |
|---|---|
| Fréchet / Hausdorff distance to the human route | Geometric closeness (goal A) |
| Cost (INR Crore) vs human and vs current generator | Economics (goal B) |
| Number and kind of rule violations | Compliance |
| Share of length within X m of the human route | Overlap |
| Profile RMSE (m) and earthwork volume difference | Vertical quality |

Baseline to beat: for goal A, the **current generator with the current `gen_*` weights**; for goal B, the **human route's cost from `evaluate.py`**.

## 5. Risks and limits

- **Small, narrow data:** 40 alignments, all DFC, mostly one terrain family. A model may learn "what DFC looks like". Do not claim it generalises to other railway types without testing on other data.
- **Only the chosen route is shown:** the reasons (land acquisition, soil, existing yards, politics, local knowledge) are not in the data. They appear as noise.
- **Mixed causes:** a human choice may come from IRPWM, a DFC-specific rule, or preference. The data cannot separate them.
- **Learned weights describe the DFC engineer:** they are search weights, not rules. Compliance always comes from the fixed parameters and the rule code.
- **Cost model not checked against real cost:** without DPR figures, "cheaper than the engineer" means cheaper under `evaluate.py`'s rates. The human and generated routes are scored by the same model, so the comparison is fair as a relative ranking, but the absolute saving in INR Crore is not validated.
- **Goal B can exploit the cost model:** a route can be "cheaper" only because something is not costed (see `NOT_INCLUDED` in `evaluate.py`, e.g. land acquisition). Review the cheapest results by hand.
- **Data hygiene:** coordinate order (N, E), CRS per zone, negative and split chainages, units.

## 6. Proposed order of work

1. LandXML reader and stitched routes (Step 0).
2. Dataset with terrain and features (Step 1); corridor layers cached to disk once per route, so training never queries the database.
3. Baseline run and violation report (Step 2).
4. Goal A: weight fitting (Step 3), then inverse RL (Step 4).
5. Goal B: cost search from the goal-A weights (Step 6b).
6. Vertical profile model (Step 5), as a separate experiment.
7. Hybrid integration (Step 7). Step 6 deferred.

## 7. Open questions

- DFC routes only, or general railway routes?
- When DPR cost figures become available: check `evaluate.py`'s total for the human routes against them before trusting goal-B savings.

Answered on 2026-12-04: goal A then B; engineering parameters and rules fixed; only `gen_*` learned; Step 6 deferred; learned profiles in a new database table; DPR cost not available.

## 8. Results of the first full run (2026-12-04)

Data: 80 windows of about 50 km cut from P1, P2 and P3; 76 prepared, 4 skipped (the human route strays more than 12 km from the straight line).
Train on P1+P2, test on P3. Run files are in `scripts/ml/runs/<name>/` in the repo (`result.json`, `log.txt`).
Profiles are in `mca.learned_profile` and `mca.params_learned`; `mca.params` is unchanged.

**Step 2, baseline.** No human window is compliant under the coded rules. Violations: nogo 511, curve_on_structure 420,
radius 131, lake_crossing 95, others 14. The human route crosses a no-go area in 42 windows, a lake in 28 and above-tier
land use in 49. In 20 windows the generator finds no route from A to B with any weights.

**Steps 3 and 4, goal A.** Mean distance from the generated route to the human route, in windows where the generator finds a route
(48 train, 8 test):

| Profile | Train mean | Test mean | Test within 250 m |
|---|---|---|---|
| database | 2,966 m | 2,192 m | 16% |
| A-v1 (CMA-ES) | 2,949 m | 2,215 m | 15% |
| A-v2 (IRL from A-v1) | 3,172 m | 1,844 m | 20% |

- Weight tuning barely changes the distance. A-v2 does better on test but worse on train. With only 8 test windows,
  that is no clear gain.
- The likely limit is the hard blocks (no-go, lake, land-use tier), not the weights. Review those rules and layers
  before further goal-A training.

**Step 5, vertical profile** (16 P3 windows, RMSE against the design level):

| Method | RMSE | Too steep (500 m stretches) |
|---|---|---|
| smoothed ground | 9.15 m | – |
| CNN alone | 9.29 m | 44% |
| grade-line DP on the ground | 7.88 m | 0% |
| CNN output, then grade-line DP | 7.05 m | 0% |

- The CNN alone is no better than the smoothed ground.
- As a proposal for the DP it improves on the plain DP by 11% and stays compliant.
- The human design sits 8.6 m above the ground on average; the DP's level sits 4.4 m above. The engineer builds higher
  than the cost model favours.

**Step 6b, goal B** (B-v1 from A-v2; 6 train and 6 test windows; evaluate.py cost only):

| Windows | Cost vs human: start | Cost vs human: B-v1 | Violations per window: start | Violations per window: B-v1 | Violations per window: human | Compliant windows (B-v1) |
|---|---|---|---|---|---|---|
| train | 0.81× | 0.80× | 6.2 | 4.7 | 9.8 | 1 of 6 |
| test | 0.94× | 0.90× | 7.5 | 5.7 | 7.0 | 0 of 6 |

- The generated routes are cheaper than the human routes and have fewer violations than them. They are still mostly
  not compliant.
- The cost leaves out what evaluate.py does not count (NOT_INCLUDED), and no DPR cost is available to check it.
  Read "cheaper" as cheaper under this model only.
