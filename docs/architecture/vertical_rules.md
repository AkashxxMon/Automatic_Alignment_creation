# Vertical rules wired into the tool (source: IRPWM 2020 + ACS to 26-09-2024)

| # | Rule | Where | Status |
|---|---|---|---|
| V1 | grade <= RG - 70/R % on curves (Para 416) | `rules/vertical.max_grade_profile` -> enforced inside the DP (`cost_surface/gradeline.py`) | enforced; curve extent = IP +/- curve_length/2; whole 500 m section takes the sharpest compensation in it (conservative) |
| V2 | vertical curve where dg >= 0.4%; Rv 4000/3000/2500 m by group A/B/C-D (Para 417) | `vertical_curves` | checked + reported (L = Rv*dg must fit inside both adjoining sections); group derived from design speed unless `route_group` set |
| V3 | LWR: > 1 in 100 flag (PCE approval); > 1 in 65 (1 in 80 zone IV) violation (Para 326) | `lwr_checks` | wired; `temp_zone` is a placeholder (2) |
| V4 | curve + steep grade: > 5 deg (4 deg zone IV) on grade steeper than 1 in 100 | `lwr_checks` | wired; applied for the whole 1/100..limit range (manual only gives end points) - conservative |
| V5 | catch siding (falling towards station, > 1 in 80), slip siding (falling away, > 1 in 100); station on straight | `station_checks`; stations = features of kind `station` (Point) | wired as violation (no siding rate exists yet) |
| V6 | P.Way life halved > 1 in 100 | `evaluate.py` | **OFF** (`steep_pway_penalty`) - scope expansion, enable only after agreement |
| V7 | sample at 20 m | `sample_spacing_m = 20` | done |

Still open (not in IRPWM): ruling gradient value (0.5% placeholder), max/min grade length (stand-in: PVI every `pvi_spacing_m` = 500 m),
yard gradient (`station_yard_gradient` None = unchecked), HFL freeboard (not modelled), X/Y structure thresholds, DFC route group,
temperature zone, BLT gradient limit in tunnels/viaducts (1 in 80; not wired).

Not wired on purpose: IRPWM sections 6-8 (temporary diversions, lifting/lowering, maintenance vehicles) - construction/maintenance only.
Vertical-curve rounding is not applied to levels (versine <= ~5 cm at Rv 3000, dg 1%).
