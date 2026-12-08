-- Views over osm_india (read-only). Geometry columns are passed through untouched so the GiST indexes
-- on osm_india are usable. ST_MakeValid is applied by the caller AFTER the index filter (some polygons are invalid).

CREATE OR REPLACE VIEW mca.v_stream AS
SELECT s.rivname, s.ordsh, c.kind, c.width_m, s.geom
FROM osm_india.streams s JOIN mca.stream_class c ON c.ordsh = s.ordsh
WHERE c.kind <> 'ignore';

DROP VIEW IF EXISTS mca.v_road;
CREATE VIEW mca.v_road AS
SELECT r.osm_id, r.name, r.highway, c.grp, c.width_m, r.geom
FROM osm_india.roads r JOIN mca.road_class c ON c.highway = r.highway AND c.charge
WHERE r.bridge IS NULL AND r.tunnel IS NULL;          -- already grade-separated segments are not charged

CREATE OR REPLACE VIEW mca.v_ht AS
SELECT l.osm_id, l.operator, l.voltage_max_v AS voltage_v, m.kv, l.geom
FROM osm_india.ht_lines l LEFT JOIN mca.ht_voltage_map m ON m.voltage_v = l.voltage_max_v
WHERE COALESCE(m.charge, true);                        -- NULL / unmapped voltage stays in (kv NULL -> param ht_unknown_kv)

CREATE OR REPLACE VIEW mca.v_constraint_raw AS
SELECT 'wildlife:'||CASE WHEN type = 'Tiger reserve' THEN 'tiger_reserve' ELSE 'corridor' END AS layer_key, name::text AS name, geom FROM osm_india.wildlife_reserves
UNION ALL SELECT 'eco_sensitive', COALESCE(name, map_name), geom FROM osm_india.eco_sensitive_zones
UNION ALL SELECT 'forest', division, geom FROM osm_india.forest_fsi
UNION ALL SELECT 'asi:'||COALESCE(boundary_type,'unknown'), COALESCE(mon_name, name), geom FROM osm_india.bhuvan_asi_boundaries
UNION ALL SELECT 'heritage:asi_monument', monumentna, geom FROM osm_india.bhuvan_asi_monuments
UNION ALL SELECT 'heritage:soi_monument', name, geom FROM osm_india.soi_monuments
UNION ALL SELECT 'heritage:fort', name, geom FROM osm_india.soi_forts_surveyed
UNION ALL SELECT 'heritage:sacred_place', location, geom FROM osm_india.bhuvan_envis_sacredplaces
UNION ALL SELECT 'heritage:waqf', name, geom FROM osm_india.bhuvan_hyderabad_waqf
UNION ALL SELECT 'heritage:christ_memorial', name, geom FROM osm_india.ncog_soi_christ_memorials
UNION ALL SELECT 'religious_place', name, geom FROM osm_india.soi_religious_places
UNION ALL SELECT 'mining:major_lease', mine_name, geom FROM osm_india.ncog_major_mining_leases
UNION ALL SELECT 'mining:major_lease', mine_name, geom FROM osm_india.ngdr_major_mining_leases_2022
UNION ALL SELECT 'mining:minor_lease', mine_name, geom FROM osm_india.ncog_minor_mining_leases
UNION ALL SELECT 'mining:minor_lease', mine_name, geom FROM osm_india.ngdr_minor_mining_leases
UNION ALL SELECT 'mining:coal_block', block_name, geom FROM osm_india.ngdr_coal_blocks
UNION ALL SELECT 'mining:coal_mine', mine_name, geom FROM osm_india.indian_coal_mines_dataset
UNION ALL SELECT 'mining:quarry', 'quarry', geom FROM osm_india.ncog_soi_quarries
UNION ALL SELECT 'mining:quarry', 'quarry', geom FROM osm_india.ngdr_mining_quarries;

DROP VIEW IF EXISTS mca.v_constraint;          -- column list changed (priority): replace cannot reorder columns
CREATE VIEW mca.v_constraint AS
SELECT r.layer_key, r.name, c.rule, c.buffer_m, c.priority, r.geom
FROM mca.v_constraint_raw r JOIN mca.constraint_class c ON c.layer_key = r.layer_key
WHERE c.rule <> 'ignore';

-- All 32 Google Open Buildings tiles as one view (built from the catalog so it needs no hand-written list).
DO $$
DECLARE sql text;
BEGIN
  SELECT string_agg(format('SELECT confidence, height, geom FROM osm_india.%I', c.relname), ' UNION ALL ' ORDER BY c.relname)
    INTO sql
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'osm_india' AND c.relkind = 'r' AND c.relname LIKE 'google\_open\_buildings\_india\_2023\_%';
  IF sql IS NULL THEN RAISE EXCEPTION 'no building tiles found in osm_india'; END IF;
  EXECUTE 'CREATE OR REPLACE VIEW mca.v_buildings AS ' || sql;
END $$;

-- HT voltage weight: min-max over the voltage levels in mca.ht_rates, lowest kV = 0, highest kV = 1, linear in between.
-- Reporting only: the Rs cost stays on mca.ht_rates until the costing is revised.
DROP VIEW IF EXISTS mca.v_ht_weights;
CREATE VIEW mca.v_ht_weights AS
SELECT kv, cost_cr,
       (kv - min(kv) OVER ())::numeric / NULLIF(max(kv) OVER () - min(kv) OVER (), 0) AS weight,
       cost_cr < max(cost_cr) OVER (ORDER BY kv ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS breaks_order
FROM mca.ht_rates;
