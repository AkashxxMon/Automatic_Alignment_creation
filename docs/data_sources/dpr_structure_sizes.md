# Structure sizes from the DPR bridge list

Source: `EWDFC_Combined_Bridge_List_as_per_DPR.md` (main corridor and extension corridor), 4,409 structures.
Length = total length of the structure along the line: spans x span length for girders / slabs, number of cells x clear width for boxes.
**ROB is counted as RUB** (as asked), so the "RUB or ROB girder" row includes the 253 ROB girders.

| Structure class (DPR) | Count | Mean length m | Median m | 90th pct m | Max m |
|---|---:|---:|---:|---:|---:|
| important bridge | 20 | 424.8 | 365.8 | 610.0 | 800.0 |
| major box superpassage | 26 | 14.5 | 15.1 | 15.1 | 15.1 |
| major girder bridge | 544 | 54.2 | 36.6 | 100.7 | 292.8 |
| minor box culvert | 2,146 | 4.3 | 3.0 | 10.0 | 12.0 |
| minor girder | 4 | 189.9 | 9.2 | 9.2 | 732.0 |
| rail flyover girder | 3 | 31.5 | 30.5 | 30.5 | 45.7 |
| rail over rail box | 2 | 14.1 | 14.1 | 14.1 | 14.1 |
| rail over rail girder | 26 | 40.5 | 45.7 | 61.0 | 76.2 |
| rub box | 1,330 | 4.6 | 4.0 | 6.0 | 12.0 |
| rub or rob girder (ROB counted as RUB) | 306 | 30.9 | 24.2 | 48.0 | 122.0 |

## How these numbers are used
- `structure_straight_extra_m = 50`: every bridge, viaduct and tunnel, and 50 m of track on each side, must be straight.
- `structure_straight_min_len_m = 10`: structures shorter than this are exempt. Almost all box culverts and RUB boxes (mean 4 to 5 m, at most 12 m) fall below it; river girder bridges (mean 54 m) and ROB girders (18 to 36 m) are above it.
- `rob_structure_m = 30`: length given to a road girder bridge (ROB) where the tool has no better figure (DPR girder road crossings average 31 m).
- Observation, not changed: the tool assumes 10 to 60 m for minor streams (`mca.stream_class.width_m`), but minor structures in the DPR are boxes averaging about 4 m (at most 12 m). The cost of minor bridges may be overstated; recalibrating it needs your decision.
