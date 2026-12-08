# MCA alignment tool: web app

Compare and rank railway alignments by cost, and generate alignments between two points. FastAPI backend, Vite/React/TypeScript/MapLibre
frontend (same layout and look as the other dashboards: header bar, glass side panel over the map, one coloured card per section,
light and dark). Everything is stored in the MCA database (schema `mca`).

```
web/
  backend/app/   main.py (REST API)  jobs.py (background jobs: progress, Stop)
  frontend/src/  App.tsx  MapView.tsx (map, drawing, point picking)  charts.tsx (cost bars, long section)  api.ts  basemaps.ts  index.css
  data/cache/    corridor DEM + water-mask downloads (reused; safe to delete)
../src/          the engine the API calls (scoring, rules, generation)      ../config/  rates and parameters
```

## Run it

```bash
web/run_backend.sh      # API + built frontend on http://127.0.0.1:8020   (HOST / PORT can be set; --reload while developing)
web/status.sh           # is it running?
web/stop_backend.sh     # stop it
web/restart_clean.sh    # restart with a clean slate: deletes ALL user data (alignments, runs, results) and the temporary files after you type RESET.
                        #   --dry-run only shows what would go; --temps-only keeps your data and clears only temporary files
web/build_frontend.sh   # after changing frontend code (the backend serves frontend/dist)
web/run_frontend.sh     # optional dev server on :5175, proxies /api to :8020
```
### Restart after a code or settings change (keeps your alignments and runs)

```bash
cd /data/Projects/MCA
web/stop_backend.sh                                   # 1. stop the running tool
.env/bin/python scripts/db_init.py                    # 2. apply database changes and seed new settings (safe to re-run; only schema mca;
                                                      #    existing rows, including settings you edited, are never overwritten)
web/build_frontend.sh                                 # 3. rebuild the web page
nohup web/run_backend.sh > web/data/backend.log 2>&1 &   # 4. start it on http://127.0.0.1:8020, logging to web/data/backend.log
sleep 3 && curl -s http://127.0.0.1:8020/api/health   # 5. check it answers
```
Steps 2 and 3 are only needed when the database scripts or the frontend changed. Do not use `restart_clean.sh` for this: it deletes your data.

The backend uses the libpq service `mca` (`~/.pg_service.conf` + `~/.pgpass`), so no credentials are in the project.
It listens on this machine only and has **no sign-in** yet: do not expose it with `HOST=0.0.0.0` on a shared network.
Open `http://127.0.0.1:8020/?run=ID` to open a saved run directly.

## The page
1. **Alignments**: draw on the map (click vertices, double-click or Enter to finish) or import GeoJSON / KML / KMZ / zipped Shapefile / GeoPackage / GML. Tick up to 10 to compare. The list is paged and filterable, and only ticked lines are loaded onto the map.
   **Fragmented lines**: a line drawn in many pieces (names like `Name_1`, `Name_2`, ...) appears as ONE entry under *Fragmented lines*, with *Show* (draw its pieces), *Join* (attach them into one alignment), *Delete* (remove its pieces) and *Join all*. *Join selected* attaches a few ticked lines (automatic order, or the order ticked); the import box can join the lines of each file on import.
2. **Generate from two points**: plot A and B on the map, type coordinates, or import a file with two points or a line. Produces up to 6 options, saved as alignments (see *Generating alignments*).
3. **Compare and rank**: engineering parameters for the run (placeholders are marked `*`), terrain model, Rank.
4. **Results**: ranking, cost breakdown, long section, rule violations, cautions, CSV and GeoJSON download, saved runs.
5. **Map**: basemap and labels.

## REST API
| Method and path | Purpose |
|---|---|
| `GET /api/health`, `GET /api/config` | database check; parameters, rates, road widths, limits |
| `GET /api/alignments/summary`, `/groups`, `/geometry` | paged list without geometry (`q`, `limit`, `offset`); fragmented lines; geometry on demand (`ids=` or `base=`) |
| `GET/POST /api/alignments`, `PATCH/DELETE /api/alignments/{id}` | full list (large), create (drawn coordinates), rename, delete |
| `POST /api/alignments/join` | attach fragments: `alignment_ids`, or `group_base`, or `all_groups`; `order`, `max_gap_m`, `reverse`, `keep_originals` |
| `POST /api/alignments/delete` | delete `ids`, or every fragment of one `group_base` |
| `POST /api/alignments/import` | upload one or more vector files |
| `POST /api/points/import` | two points (or the ends of a line) for generation |
| `POST /api/generate` | start route generation (job) |
| `POST /api/runs` | start scoring and ranking of chosen alignments (job); `overrides` apply to that run only |
| `GET /api/jobs/{id}`, `POST /api/jobs/{id}/cancel` | progress and result; Stop |
| `GET /api/runs`, `GET/DELETE /api/runs/{id}` | saved runs |
| `GET /api/runs/{id}/export.csv`, `export.geojson` | downloads |

## Houses, towns and structures
- **Houses to remove.** The line will later need a corridor about 500 m wide (`corridor_width_m`), so the whole picture is the buildings inside that strip, not only under the centreline. They come from the Google Open Buildings footprints in the database (confidence at least 0.7) and are priced as R&R at `r_and_r_per_house_cr` per house (0.25 Cr, a placeholder: no rate exists in the documents). R&R is part of the total cost and the generated routes avoid houses (the same grid prices every cell).
- **Towns and cities are gone around.** A town is a large (at least 1 km², 1,500 buildings), dense (800 buildings per km²) cluster of buildings that also has a street network; a village is smaller and is simply costly through the house count. A generated route's cost through a town is multiplied by 30; near A and B (stations are in towns) a town is not avoided. A line through a town is reported as a caution with its length.
- **Viaducts and long bridges are for rivers, tunnels for ridges.** A viaduct where no river crosses (a valley or dip) is a rule violation (`viaduct_not_over_river`) and is priced up in generation. Lakes and reservoirs are never crossed (see below).
- **Icons on the alignment** (selected alignment of the results; toggle in card 5): tunnel (purple dashed stretch and arch portals), viaduct (orange stretch with piers), bridge over a major river (blue), minor bridge, ROB and RUB (tags), power line crossing (bolt), town or city passed through (grey band and houses icon), protected area (leaf). Click an icon for details; the small ones (ROB, RUB, power line, minor bridge) appear when zoomed in. The *Important points* list in the results zooms to a tunnel, viaduct or bridge.

## Generating alignments
- **Lakes and reservoirs are always gone around, never bridged.** A water body is a lake when it is broad and compact (widest point at least 500 m across and area/extent² of at least 0.08); a river, however wide in flood, is long and thin and is not. Routes also keep a 1 km setback from a shore so they can curve round it. If a lake blocks the corridor, the corridor is widened by itself (the GPU engine has no ceiling; see *Route generation on the GPU*). If it still cannot be passed, generation stops with an explanation instead of bridging the water.
- **Long bridges are only for major rivers** (up to 3,000 m); a minor river or stream may have a bridge of at most 300 m, and water with no river through it (a pond or lake) may not be crossed. The ranking flags a violation otherwise (`lake_crossing`, `bridge_length`).
- **Three options of different kinds, on eight weighted criteria.** Many routes are found (different weightings including a flat-land one, ridge scales and shore setbacks) and each is scored with the exact engine. Every criterion is scaled across the candidates (the lowest value scores 1, the highest 0) and weighted: route length 20%, total curve length 10%, major bridge length 10%, tunnel + viaduct length 15%, ROBs 15% (the criteria sheet's RFOs: no railway layer is mapped, so the ROBs are used), forest length 10%, houses 10%, power towers 10% (`mca_w_*`). **Option 1, best fit**: highest blend of 80% weighted criteria and 20% cost (`mca_class_share`). **Option 2, flat lands**: no tunnel or the least, then the least tunnel + viaduct, then the better score. **Option 3, balanced**: half of option 1's blend and half of how little tunnel and viaduct it has. A route with a curve below the minimum radius is only offered when there are not enough clean ones. Each option's `meta` carries its score, the eight values and their scaled scores.
- **Curves and grade line.** Curves use `preferred_radius_m` (1,750 m) wherever it fits: a larger radius only for a deflection too small for it, a smaller one only when there is no room. Each intersection point costs `gen_ip_equiv_m` (250 m of line), so the lines have few, long legs. The grade line is fitted with a cost premium for cuts deeper than `cut_target_m` (1.2 m) and banks higher than `fill_target_m` (5 m), so it follows the ground and goes deeper or higher only where it has to; the reported cost never includes the premium. The tunnel and viaduct thresholds (`max_cut_m`, `max_fill_m`) are unchanged.
- **Crossings.** Every crossing carries the acute angle at which the line meets it: the map popup of a bridge, ROB or power line gives it with the skew, and the Details card lists the crossings with an ⓘ button for each.
- All thresholds are parameters in `mca.params` (`lake_*`, `bridge_max_*`, `gen_*`), placeholders until confirmed.

## Route generation on the GPU
Generation uses the GPU engine when PyTorch sees a CUDA card (`MCA_ENGINE=classic` switches back to the CPU engine; `MCA_DEVICE=cpu` forces torch onto the CPU, used by the tests).
1. **Wide search, no corridor ceiling.** The half-width starts at the corridor you give and grows x2.2 with a coarser grid each time (30 m up to 500 m). It stops when plain ground joins A and B, or when `gen_widen_patience` widenings in a row bring nothing better, or when the next width would not fit the memory available (GPU or RAM). At each width the lightest kind of ground that joins A and B is found (open land, farmland, built-up, narrow water, wide water).
2. **Where water must be crossed (gateways).** With the cost field from A and from B, the cost of the best route through every cell is known. Water cells within `gen_gateway_margin` (25%) of the best route are the candidate crossing places; each of the best `gen_gateways` (at least 3 km apart) gets its own route, with every other crossing of that water forbidden. So the alternatives differ in where the water is crossed, and the cost of the detour to a narrow crossing is part of the choice. The places are in the option's `meta.gateways`.
3. **Heading-aware search.** The state is (cell, heading): a change of direction costs `gen_ip_equiv_m` metres of ordinary line plus `gen_turn_rad_equiv_m` per radian, so straight track is preferred from the start instead of being recovered from a staircase. The intersection points are then placed on the vector line by a dynamic programme that keeps every curve valid and every bridge or ROB on a straight with `structure_straight_extra_m` clear either side.
4. **Detailed search in a band, or in segments.** The band round the coarse route is searched at `gen_fine_res_m` (10 m; coarser only if memory demands). A coarse route longer than 1.5 x `gen_segment_km` is cut at straight stretches into segments of about that length, searched one after another (memory is that of one segment), joined, and checked together; the first `gen_families` coarse routes that really differ are refined. There is no limit on the distance between A and B other than a sanity limit of 3,500 km.
- Memory caps: grids are limited to 70% of the free GPU memory and 45% of the free RAM; water bodies of a very large corridor are analysed on a coarser copy of the water mask.
- After changing parameters run `.env/bin/python scripts/db_init.py` to seed the new `gen_*` values.

## Curves
The map shows the designed alignment, not just the drawn points:
- **A few-IP line** (hand drawn, generated): each turning point gets a fitted curve (transition, circular arc, transition) at the largest radius that fits between its neighbours and is at least the minimum radius for the design speed. The drawn polyline stays visible as a thin dashed line. A turn with no feasible curve stays a sharp corner and is reported as a violation.
- **A digitised line** (thousands of tiny segments, e.g. a surveyed alignment): its curves are already in the geometry, so there is nothing to fit. The radius is measured along the line (curvature over a sliding window) and every continuous bend is one curve. A line is treated this way when its median segment is under 60 m, or when it has many vertices most of which could not hold an IP curve.
- Each curve is drawn as a thicker stretch (red when sharper than the minimum radius for the design speed, which follows the speed in card 3); click it for its radius. The Results card lists the sharpest curves, and rule violations of the selected line are marked in red on the map.
- Measured radii are accurate to about 5-20%, so a curve within 5% of the minimum radius passes. Transition lengths and superelevation of a digitised line are not checked.

## Joining fragments
The join works out which end of which piece continues into which. Two ends are candidates when they are within the gap limit; a pair is ranked by its gap and by how far the line would have to turn (0° = straight on), and a pair that would fold back (over 120°) is rejected. So at a junction the straight-through piece is chosen, and two parallel lines a few metres apart are not mixed up. A spatial index makes it fast (5,000 pieces take about 0.2 s). Gaps up to the limit (default 300 m) are bridged with a straight connector and reported; if the pieces do not form one chain nothing is joined and the error names the nearest gap.

**Preview** (button on each fragmented line and in *Join selected*) shows the result without saving: how many joints touch exactly, which gaps were bridged, where the line turns sharply (over 45°), where three or more pieces meet, and the two ends A and B, all marked on the map (click a dot for details). *Join now* then saves it. Empty and duplicate pieces are ignored. The pieces are kept unless you ask to delete them, and *Join all* never deletes them in the same step. A fragment is an alignment named `<base>_<digits>`; lines with the same base and two or more pieces form a group.

## Limits to know
- Scoring downloads terrain for the **bounding box** of an alignment (limit 40 million cells at 30 m). Long, diagonal alignments (a few hundred km) exceed it: split them into sections, or wait for corridor-only terrain.
- Only alignments that meet every hard rule get a rank; the others are listed after them with their violations and a grey cost order.
- Generated alignments come from a cost-surface path search, which cannot apply direction-dependent rules (ruling gradient, river skew): they must be scored, and often show violations.
- Terrain is Copernicus GLO-30 (or SRTM) downloaded for the corridor: surface heights, ~30 m. River widths are measured from the JRC water extent where it shows the crossing, else assumed by stream order.
- Not in the cost: land and R&R, forest compensation, stations, OHE/S&T, culverts, retaining walls. See `docs/architecture/assumptions.md`.
- Basemaps are public tile services that need no key (Google Hybrid / Satellite / Roadmap / Terrain, OpenStreetMap, Esri imagery, streets and topo, CARTO light and dark, OpenTopoMap); respect their usage terms. The Google tiles are for looking at the map, not for bulk download.
