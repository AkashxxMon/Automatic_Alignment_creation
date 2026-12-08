-- Migration (idempotent): road class groups + standard widths, UI alignments, per-line detail.

-- Standard carriageway width per road group (all-India average, PLACEHOLDERS to be confirmed):
--   NH 10.0 m (mix of 2-lane 7 m and 4-lane 14 m), SH 7.0 m, OTHER (district/arbitrary) 5.5 m, LOCAL 3.75 m.
-- The data has no usable width (OSM width tag on ~1% of roads); ROB/RUB cost is per structure, so width is carried and
-- reported but not yet priced.
ALTER TABLE mca.road_class ADD COLUMN IF NOT EXISTS grp text;
ALTER TABLE mca.road_class ADD COLUMN IF NOT EXISTS width_m numeric;
UPDATE mca.road_class SET grp = CASE
  WHEN highway IN ('motorway','motorway_link','trunk','trunk_link','primary','primary_link') THEN 'NH'
  WHEN highway IN ('secondary','secondary_link') THEN 'SH'
  WHEN highway IN ('tertiary','tertiary_link','unclassified','road') THEN 'OTHER'
  ELSE 'LOCAL' END
WHERE grp IS NULL;
UPDATE mca.road_class SET width_m = CASE grp WHEN 'NH' THEN 10.0 WHEN 'SH' THEN 7.0 WHEN 'OTHER' THEN 5.5 ELSE 3.75 END
WHERE width_m IS NULL;

-- Alignments created in the web UI (drawn, imported or generated), independent of any run.
CREATE TABLE IF NOT EXISTS mca.alignments (
  alignment_id bigserial PRIMARY KEY,
  name       text NOT NULL,
  source     text NOT NULL CHECK (source IN ('drawn','imported','generated')),
  geom       geometry(LineString,4326) NOT NULL,
  meta       jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS alignments_geom_idx ON mca.alignments USING gist (geom);

ALTER TABLE mca.line_results ADD COLUMN IF NOT EXISTS detail jsonb;   -- profile, curves, structures, crossings, cautions ...
ALTER TABLE mca.runs ADD COLUMN IF NOT EXISTS summary jsonb;
