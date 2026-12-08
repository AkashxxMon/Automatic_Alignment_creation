"""Loads rates and engineering parameters from /config (JSON, no extra dependency)."""
from __future__ import annotations
import json
from dataclasses import dataclass, field, fields
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@dataclass(frozen=True)
class Params:
    design_speed_kmph: float = 120.0
    ruling_gradient: float = 0.005          # 1 in 200  (P)
    max_fill_m: float = 12.0                # X: fill above this -> viaduct (P)
    max_cut_m: float = 25.0                 # Y: cut deeper than this -> tunnel (P)
    formation_width_m: float = 10.0         # (P)
    fill_side_slope: float = 2.0            # H per 1 V (P)
    cut_side_slope: float = 1.0             # (P)
    ref_height_m: float = 8.0               # unit-cost basis: 8 m avg cut/fill
    min_effective_height_m: float = 1.0     # earthwork never costs less than this height (P)
    preferred_radius_m: float = 1750.0      # curves use this radius wherever it fits; a larger one only for a deflection too small for it, a smaller one only when there is no room (P)
    min_straight_m: float = 50.0            # between curves (P)
    min_deflection_deg: float = 0.25        # below this no curve is provided (P)
    max_skew_deg: float = 30.0
    rub_min_fill_m: float = 6.0             # formation height above ground needed for a RUB, else ROB (P)
    minor_default_span_m: float = 12.0      # when a stream has no width attribute (P)
    track_factor: float = 1.0               # 2.0 if double line (unconfirmed)
    sample_spacing_m: float = 20.0          # IRPWM p.345: gradient diagram every 20 m
    # --- vertical rules (IRPWM 2020 + ACS 26-09-2024); see docs/architecture/vertical_rules.md
    pvi_spacing_m: float = 500.0            # grade-section length = PVI spacing (P; max/min grade length is an open item)
    grade_dz_m: float = 0.25                # vertical resolution of the grade-line search
    route_group: str | None = None          # A/B/C/D; None -> derived from design speed (P, DFC not classified in IRPWM)
    temp_zone: int = 2                      # LWR temperature zone I-IV (P)
    station_approach_m: float = 1000.0      # window checked for catch/slip siding rule (P)
    station_yard_length_m: float = 1000.0   # yard length for 'station on straight' + yard grade (P)
    station_yard_gradient: float | None = None  # Schedule of Dimensions value; None = not checked (open item)
    station_snap_m: float = 100.0           # station point must be this close to the line
    ht_unknown_kv: int = 132                # kV assumed for HT lines with no voltage in the data (P)
    crossing_merge_m: float = 25.0          # stream/river crossings of one kind closer than this count once (reach joints)
    corridor_width_m: float = 500.0         # the line will later need about this corridor: houses inside it are the ones to be removed (P)
    building_min_confidence: float = 0.7    # Google Open Buildings confidence at or above which a footprint counts as a building (P)
    r_and_r_per_house_cr: float = 0.25      # land + structure + resettlement per house removed, INR Crore (P, no rate in the documents)
    gen_house_mult: float = 2.0             # extra weight on houses in the generated routes' cost surface, so they avoid them (P)
    urban_density_per_km2: float = 800.0    # smoothed building density at or above which ground is built up (P)
    urban_streets_per_km2: float = 8.0      # ... and street ways per km2 at or above which it has a street network (P)
    urban_min_area_km2: float = 1.0         # a built-up area is a town / city when it is at least this large (a village is smaller) (P)
    urban_min_buildings: int = 1500         # ... and holds at least this many buildings (P)
    gen_urban_mult: float = 30.0            # a generated route's cost through a town / city is multiplied by this: it goes around (P)
    urban_endpoint_exempt_m: float = 2500.0 # near A and B (stations are in towns) a town is not avoided (P)
    viaduct_river_tolerance_m: float = 200.0  # a viaduct this close to a river crossing is a river viaduct (P)
    viaduct_min_check_m: float = 100.0      # viaducts shorter than this are not checked for a river (P)
    gen_valley_viaduct_mult: float = 10.0   # a viaduct where no river is near (a valley) costs this much more in generation (P)
    water_tol_m: float = 60.0               # a river centreline within this of a water run belongs to it
    water_step_m: float = 10.0              # sampling step along the line when measuring water spans
    water_body_min_m: float = 100.0         # water crossed with no stream line, at least this long, is charged as a major bridge
    gen_slope_ref: float = 0.03             # route generation: ground slope at which terrain cost has risen (P)
    gen_slope_weight: float = 6.0           # extra cost multiplier at gen_slope_ref (P)
    gen_slope_cap: float = 40.0             # largest terrain cost multiplier (P)
    gen_water_mult: float = 3.0             # extra weight on any water crossed, beyond its bridge cost (depth, scour, environment) (P)
    gen_tunnel_mult: float = 2.0            # extra weight on stretches that would need a tunnel or a viaduct (P)
    gen_relief_sigma_m: float = 4000.0      # ground is compared with its smoothed level over about this distance to find ridges / valleys; a line at the ruling gradient needs km to climb a ridge (P)
    gen_cost_band_pct: float = 5.0          # alternatives whose cost is within this % of the cheapest remaining one are ordered by constructability (P)
    gen_score_candidates: bool = True       # score every candidate with the exact engine and choose the alternatives by their real result
    gen_corridor_max_km: float = 100.0      # the first, coarse search widens the corridor (half-width) up to this, on a coarser grid at each step, to find a way over open ground (P)
    gen_ip_equiv_m: float = 250.0           # GPU engine: each intersection point costs as much as this many metres of ordinary line (fewer, longer legs) (P)
    gen_heading_search: bool = True         # GPU engine: search on (cell, heading) so turning costs something and straight track is preferred from the start (P)
    gen_turn_rad_equiv_m: float = 300.0     # GPU engine: each radian of turning costs as much as this many metres of ordinary line, on top of gen_ip_equiv_m per turn (P)
    gen_segment_km: float = 80.0            # GPU engine: a coarse route longer than 1.5x this is refined in segments of about this length, one after another (P)
    gen_families: int = 3                   # ... for the first this many coarse routes (cheapest first) (P)
    gen_variants_long: int = 3              # ... and the first of them gets this many candidates (P)
    mca_w_length: float = 0.20              # multi-criteria weights of the alternatives (sum 100%): route length, total curve length, major bridge length,
    mca_w_curve: float = 0.10               # tunnel + viaduct length, ROBs, forest length, houses (habitation), power towers affected (P)
    mca_w_bridge: float = 0.10
    mca_w_tunnel: float = 0.15
    mca_w_rob: float = 0.15
    mca_w_forest: float = 0.10
    mca_w_houses: float = 0.10
    mca_w_towers: float = 0.10
    mca_class_share: float = 0.80           # option 1 (best fit) ranks by this share of the weighted criteria and the rest by cost (P)
    cut_target_m: float = 1.2               # the grade line prefers cuts no deeper than this on average; deeper only where the ground needs it (P)
    fill_target_m: float = 5.0              # ... and banks no higher than this (P)
    earth_excess_premium: float = 0.15      # extra earthwork cost per target-depth of cut / fill beyond the targets, when fitting the grade line (P)
    gen_gateways: int = 4                   # GPU engine: how many different places to cross an unavoidable water barrier are tried (P)
    gen_gateway_margin: float = 0.25        # ... a crossing place counts if the route through it costs at most this much more than the best (P)
    gen_widen_patience: int = 2             # GPU engine: the wide search keeps widening until this many widenings in a row have not improved the result (P)
    gen_fine_res_m: float = 10.0            # GPU engine: grid size of the detailed search in m (coarser only if the band would not fit the device memory) (P)
    gen_max_cells_m: float = 60.0           # GPU engine: most cells of the detailed grid, in millions (P)
    gen_band_km: float = 4.0                # the detailed search then works only within this half-width of the best coarse route(s) (P)
    lake_min_width_m: float = 500.0         # water at least this wide AND compact (below) is a lake / reservoir: always gone around (P)
    lake_compactness_min: float = 0.08      # area / (extent)^2 of the water body: a reservoir is broad (>= this), a river is long and thin (below it) (P)
    gen_lake_setback_m: float = 1000.0      # generated routes keep this far from a lake / reservoir shore, so they can curve round it at a radius the line can take (about R_min) (P)
    lake_cross_tolerance_m: float = 50.0    # a lake edge touched for less than this is ignored (P)
    bridge_max_major_m: float = 3000.0      # the longest bridge allowed, and only over a MAJOR river (P)
    bridge_max_minor_m: float = 300.0       # the longest bridge over a minor river / stream; anything longer is not a stream (P)
    structure_straight_extra_m: float = 50.0  # a bridge, viaduct or tunnel must lie on a straight, and so must this much track before and after it (P, set in the Limits card)
    structure_straight_min_len_m: float = 10.0  # structures shorter than this (box culverts, RUBs: DPR average 4-5 m) may sit on a curve (P)
    rob_structure_m: float = 30.0           # length of a road girder bridge (ROB) along the line: DPR average of the girder road crossings is 31 m (P)
    grade_comp_round_n: int = 5             # the curve-compensated gradient 1 in N is rounded UP to a multiple of this, as in the Grade Compensation Sheet (0 = no rounding)
    viaduct_max_m: float = 2000.0           # the longest single viaduct allowed; longer is reported as a rule violation (P, set in the Limits card)
    tunnel_max_m: float = 10000.0           # the longest single tunnel allowed; longer is reported as a rule violation (P, set in the Limits card)
    gen_straighten_slack: float = 0.06      # route generation straightens the raster path wherever that costs at most this much more (P)
    gen_smooth_slack: float = 0.25          # ... and rounds it into longer tangents and fewer IPs unless that costs more than this much extra on the (rough) cost surface: a guard against absurd shortcuts (P)
    gen_caution_mult: float = 1.3           # soft penalty on 'caution' cells (forest, mining, ...) (P)
    gen_penalty_band_m: float = 1500.0      # later alternatives are pushed away from earlier ones within this distance
    gen_penalty_mult: float = 1.4           # ... by this cost multiplier
    steep_pway_penalty: bool = False        # V6 life-cycle penalty (scope expansion) - OFF by default
    steep_pway_multiplier: float = 2.0      # P.Way life halved steeper than 1 in 100


@dataclass(frozen=True)
class Rates:
    earth_per_km: float = 3.50
    drains_per_km: float = 1.50
    tunnel_per_km: float = 250.0
    pway_per_km: float = 3.20
    major_bridge_per_m: float = 0.20
    minor_bridge_per_m: float = 0.26
    viaduct_per_m: float = 0.15
    rob_each: float = 36.0
    rub_each: float = 5.0
    ht_crossing_each: dict = field(default_factory=lambda: {
        11: 0.09, 33: 0.19, 66: 3.50, 110: 2.00, 132: 3.00, 220: 5.00, 400: 13.00, 765: 22.00, 800: 36.00})


def _load(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


def load_params(path: str | None = None, **overrides) -> Params:
    d = _load("params.json") if path is None else json.load(open(path))
    d.update(overrides)
    names = {f.name for f in fields(Params)}
    return Params(**{k: v for k, v in d.items() if k in names})


def load_rates(path: str | None = None, **overrides) -> Rates:
    d = _load("rates.json") if path is None else json.load(open(path))
    ht = {int(k): v for k, v in d.pop("ht_crossing_each", {}).items() if not k.startswith("_")}
    d.update(overrides)
    names = {f.name for f in fields(Rates)}
    kw = {k: v for k, v in d.items() if k in names}
    if ht:
        kw["ht_crossing_each"] = ht
    return Rates(**kw)
