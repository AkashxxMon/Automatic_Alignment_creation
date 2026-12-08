# Stage-1 assumptions (every one is a placeholder or approximation - explain to teammates)

Placeholders in config/params.json (not from source documents): design speed 120, ruling gradient 1 in 200,
X max fill 12 m (viaduct above), Y max cut 25 m (tunnel below), formation width 10 m, side slopes 2:1 fill / 1:1 cut,
min straight between curves 50 m, no curve below 0.25 deg deflection, RUB only if formation >= 6 m above ground (else ROB),
default minor-stream span 12 m, track factor 1.0 (single line).

Cost model
- Earth cost = 3.5 Cr/km x (cross-section area / area at 8 m), min effective height 1 m. Drains only where earth. P-way everywhere.
- Viaduct = 0.15 Cr/m x 1000, tunnel = 250 Cr/km, replace earth + drains over that stretch. Rates x track_factor (bridges, viaduct, tunnel, P-way).
- Crossings inside a tunnel/viaduct stretch are not charged again. River span = width / sin(crossing angle).
- NOT in cost: land, R&R, forest compensation, stations/yards, OHE/S&T, culverts, retaining walls, extra for mega/important bridges, LT lines.
- 66 kV rate (3.50 > 110 kV 2.00) used as given - probable typo.

Rules
- Curve radius: R >= R_min(design speed) from curve sheet formulas. Goods-train cant-excess check (65 km/h, limit 75 mm) is treated as HARD;
  it makes R_min(120) = 810 m (speed alone: ~695 m). In the source sheet it is only a warning - confirm.
- Tangent room on a segment shared by two curves is split 50/50 after min straight (conservative).
- No curve may overlap a tunnel or a major bridge (viaduct curves allowed).
- River crossing skew > 30 deg is a violation. No-go polygons: any entry is a violation.
- Costs use polyline chainage, not curve-shortened length.

Vertical
- Grade line is the cost-optimal piecewise-linear line (DP over PVIs every 500 m, placeholder for the missing grade-length rule),
  with IRPWM rules V1-V5 - see vertical_rules.md. No HFL/freeboard -> structure cost still somewhat optimistic.
