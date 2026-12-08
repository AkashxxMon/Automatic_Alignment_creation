-- Seeds. ALL values are placeholders/assumptions unless the note says "source".
-- Edit freely with UPDATE; re-running this file will NOT overwrite your edits.

-- streams.ordsh is 1..11 (stream order). Data has NO widths -> widths below are ASSUMED spans.
INSERT INTO mca.stream_class(ordsh,kind,width_m,note) VALUES
 (1,'ignore',NULL,'gully/culvert-size: no culvert rate exists'),
 (2,'ignore',NULL,'culvert-size: no culvert rate exists'),
 (3,'stream_minor',10,'assumed span'),
 (4,'stream_minor',20,'assumed span'),
 (5,'stream_minor',30,'assumed span'),
 (6,'stream_minor',60,'assumed span'),
 (7,'river_major',100,'assumed span; first order treated as major'),
 (8,'river_major',250,'assumed span'),
 (9,'river_major',500,'assumed span'),
 (10,'river_major',1000,'assumed span'),
 (11,'river_major',2000,'assumed span (Ganga/Brahmaputra scale)')
ON CONFLICT DO NOTHING;

-- roads.highway (OSM). Public roads need grade separation (no level crossings on DFC); tracks/paths do not.
INSERT INTO mca.road_class(highway,charge,note) VALUES
 ('motorway',true,NULL),('motorway_link',true,NULL),('trunk',true,NULL),('trunk_link',true,NULL),
 ('primary',true,NULL),('primary_link',true,NULL),('secondary',true,NULL),('secondary_link',true,NULL),
 ('tertiary',true,NULL),('tertiary_link',true,NULL),('unclassified',true,NULL),
 ('residential',false,'ASSUMPTION: village/urban lanes are not given individual ROB/RUB (diverted/merged via service roads). With true, 57 of 98 road crossings on a 34 km test line were residential. CONFIRM.'),
 ('living_street',false,'as residential'),('road',true,NULL),
 ('service',false,'access/yard roads'),('track',false,'farm tracks'),('path',false,NULL),('footway',false,NULL),
 ('steps',false,NULL),('pedestrian',false,NULL),('cycleway',false,NULL),('bridleway',false,NULL),
 ('construction',false,NULL),('proposed',false,NULL),('services',false,NULL),('corridor',false,NULL),
 ('platform',false,NULL),('busway',false,NULL),('rest_area',false,NULL),('bus_stop',false,NULL),
 ('raceway',false,NULL),('emergency_access_point',false,NULL),('stop',false,NULL)
ON CONFLICT DO NOTHING;

-- ht_lines.voltage_max_v -> kV of the rate table. NULL voltage (2577 lines) handled in code via param ht_unknown_kv.
INSERT INTO mca.ht_voltage_map(voltage_v,kv,charge,note) VALUES
 (11000,11,true,'LT/distribution crossing rate (cost doc: 11 kV 0.09)'),
 (12000,11,true,'treated as 11 kV'),(22000,33,true,'treated as 33 kV (nearest rate above)'),
 (31000,33,true,NULL),(33000,33,true,'cost doc: 33 kV 0.19'),(35000,33,true,NULL),(46000,66,true,'nearest rate above'),
 (66000,66,true,'rate 3.50 > 110 kV rate: probable typo in source'),(100000,110,true,'nearest rate'),
 (110000,110,true,NULL),(110006,110,true,'data typo'),(132000,132,true,NULL),(200000,220,true,'nearest rate above'),
 (220000,220,true,NULL),(230000,220,true,NULL),(320000,400,true,'nearest rate above'),(400000,400,true,NULL),
 (500000,400,true,'HVDC 500 kV: no rate; 400 kV used'),(660000,765,true,'HVDC: no rate; 765 kV used'),
 (750000,765,true,NULL),(765000,765,true,NULL),(800000,800,true,NULL),(1200000,800,true,'no rate; 800 kV used'),
 (25000,NULL,false,'25 kV railway traction OHE - not a utility crossing')
ON CONFLICT DO NOTHING;

-- Constraint rules. nogo = hard violation if the alignment enters; caution = reported (count, length), no violation.
-- Barrier-vs-cost for forest/mining is an OPEN decision (no compensation rate exists), hence 'caution'.
INSERT INTO mca.constraint_class(layer_key,rule,buffer_m,note) VALUES
 ('wildlife:tiger_reserve','nogo',0,'tiger reserve polygons'),
 ('wildlife:corridor','caution',0,'wildlife corridors: avoid, not legally barred (confirm)'),
 ('eco_sensitive','caution',0,'ESZ permits regulated activity (confirm)'),
 ('forest','caution',0,'FSI forest divisions; needs compensation rate to become a cost'),
 ('asi:protected','nogo',0,'ASI protected area'),
 ('asi:prohibited','nogo',0,'ASI prohibited zone (100 m)'),
 ('asi:regulated','caution',0,'ASI regulated zone (300 m): permission needed'),
 ('asi:unknown','caution',0,NULL),
 ('heritage:asi_monument','caution',100,'point; boundaries layer already carries the legal zones'),
 ('heritage:soi_monument','caution',50,NULL),('heritage:fort','caution',50,NULL),
 ('heritage:sacred_place','caution',50,NULL),('heritage:waqf','caution',30,NULL),
 ('heritage:christ_memorial','caution',30,NULL),
 ('religious_place','caution',30,'985k points; social impact'),
 ('mining:major_lease','caution',0,'union of ncog + ngdr 2022 (may overlap)'),
 ('mining:minor_lease','caution',0,'union of ncog + ngdr (may overlap)'),
 ('mining:coal_block','caution',0,NULL),('mining:coal_mine','caution',100,'point'),('mining:quarry','caution',50,NULL)
ON CONFLICT DO NOTHING;

INSERT INTO mca.layer_catalog(table_name,role,used_for,note) VALUES
 ('streams','used','crossings: stream_minor / river_major by ordsh via mca.stream_class','17M reaches; no width attribute'),
 ('roads','used','crossings: ROB/RUB via mca.road_class (OSM)','bridge/tunnel segments excluded (already grade-separated)'),
 ('ht_lines','used','HT/LT crossings via mca.ht_voltage_map','2577 lines have no voltage'),
 ('wildlife_reserves','used','constraint (tiger reserve = nogo, corridor = caution)',NULL),
 ('eco_sensitive_zones','used','constraint (caution)','5 invalid geometries: ST_MakeValid used'),
 ('forest_fsi','used','constraint (caution)','1971 invalid geometries: ST_MakeValid used'),
 ('bhuvan_asi_boundaries','used','constraint (protected/prohibited nogo, regulated caution)',NULL),
 ('bhuvan_asi_monuments','used','constraint (caution, buffered)',NULL),
 ('soi_monuments','used','constraint (caution, buffered)',NULL),('soi_forts_surveyed','used','constraint (caution, buffered)',NULL),
 ('bhuvan_envis_sacredplaces','used','constraint (caution, buffered)',NULL),('bhuvan_hyderabad_waqf','used','constraint (caution, buffered)',NULL),
 ('ncog_soi_christ_memorials','used','constraint (caution, buffered)',NULL),('soi_religious_places','used','constraint (caution, buffered)',NULL),
 ('ncog_major_mining_leases','used','constraint (caution)',NULL),('ngdr_major_mining_leases_2022','used','constraint (caution)',NULL),
 ('ncog_minor_mining_leases','used','constraint (caution)',NULL),('ngdr_minor_mining_leases','used','constraint (caution)',NULL),
 ('ngdr_coal_blocks','used','constraint (caution)',NULL),('indian_coal_mines_dataset','used','constraint (caution, buffered)',NULL),
 ('ncog_soi_quarries','used','constraint (caution)',NULL),('ngdr_mining_quarries','used','constraint (caution, buffered)',NULL),
 ('google_open_buildings_india_2023_*','used','social metric: buildings + footprint in RoW (mca.v_buildings, 32 tiles)','not a cost: no land/R&R rate'),
 ('railways','not wired','existing rail: junctions / crossings of IR not modelled yet','needed for DFC-IR connections (Mode 2)'),
 ('rivers','not wired','named rivers (major/minor flag, no width)','streams give uniform order+geometry; could name crossings later'),
 ('roads_india','not wired','second road source (class/NH no.)','overlaps OSM roads: wiring both would double count crossings'),
 ('ht_towers','not wired','tower points',NULL),
 ('ngdr_coalfields_basinal_area','not wired','coalfield basin extent','basin, not a mine; Mode 2 mineral proximity'),
 ('ngdr_mineral_deposits','not wired','mineral proximity (Mahesh #17)','Mode 2'),('ngdr_critical_minerals','not wired','mineral proximity','Mode 2'),
 ('ncog_ngdr_mineral_map','not wired','mineral proximity','Mode 2'),('ngsr_metallozenic_points','not wired','info',NULL),
 ('ngsr_metallozenic_zones','not wired','info',NULL),('ngdr_mining_exploration_blocks','not wired','exploration blocks are not constraints',NULL),
 ('ngdr_mining_exploration_drilling_boreholes','not wired','info',NULL),('ngdr_mining_leases_other','not wired','info; may overlap other lease layers',NULL),
 ('ngdr_mining_quarries_with_commodity','not wired','duplicate of ngdr_mining_quarries',NULL),
 ('ngdr_auction_handed_over_blocks','not wired','info',NULL),('ngdr_blocks_future_projects','not wired','info',NULL)
ON CONFLICT DO NOTHING;
