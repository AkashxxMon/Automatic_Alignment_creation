-- Buildings (count, footprint) within dist_m of a line (EPSG:4326). Metric only - NOT a cost.
-- Buildings are matched with the GiST index of each tile on the buffer's bbox, then exact intersection.
CREATE OR REPLACE FUNCTION mca.buildings_near(line geometry, dist_m double precision)
RETURNS TABLE(n bigint, footprint_m2 double precision)
LANGUAGE sql STABLE AS $$
  WITH b AS (SELECT ST_Buffer(line::geography, dist_m)::geometry AS g)
  SELECT count(*)::bigint, COALESCE(sum(ST_Area(v.geom::geography)), 0)::double precision
  FROM mca.v_buildings v, b
  WHERE v.geom && b.g AND ST_Intersects(v.geom, b.g)
$$;
