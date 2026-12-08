-- MCA tool schema. Everything lives in schema "mca"; osm_india is only READ.
-- Idempotent: safe to re-run (IF NOT EXISTS; seeds use ON CONFLICT DO NOTHING so manual edits survive).
CREATE SCHEMA IF NOT EXISTS mca;

-- ---------- configuration (single source of truth when running with --db) ----------
CREATE TABLE IF NOT EXISTS mca.params (
  key    text PRIMARY KEY,
  value  jsonb NOT NULL,
  status text NOT NULL DEFAULT 'placeholder' CHECK (status IN ('placeholder','confirmed','source')),
  note   text
);
CREATE TABLE IF NOT EXISTS mca.rates (            -- INR Crore, from 'Unit Costs (DFC)'
  key    text PRIMARY KEY,
  value  numeric NOT NULL,
  unit   text, source text, note text
);
CREATE TABLE IF NOT EXISTS mca.ht_rates (          -- tower-raising / crossing cost by voltage
  kv      int PRIMARY KEY,
  cost_cr numeric NOT NULL,
  note    text
);

-- ---------- classification of osm_india layers into tool concepts ----------
CREATE TABLE IF NOT EXISTS mca.stream_class (      -- streams.ordsh -> what a crossing means
  ordsh int PRIMARY KEY,
  kind  text NOT NULL CHECK (kind IN ('ignore','stream_minor','river_major')),
  width_m numeric,                                  -- ASSUMED span; the data has no widths
  note  text
);
CREATE TABLE IF NOT EXISTS mca.road_class (        -- roads.highway -> needs ROB/RUB?
  highway text PRIMARY KEY,
  charge  boolean NOT NULL,
  note    text
);
CREATE TABLE IF NOT EXISTS mca.ht_voltage_map (    -- ht_lines.voltage_max_v -> kV key of mca.ht_rates
  voltage_v int PRIMARY KEY,
  kv        int,
  charge    boolean NOT NULL DEFAULT true,
  note      text
);
CREATE TABLE IF NOT EXISTS mca.constraint_class (  -- per constraint layer_key: hard barrier / report only / ignore
  layer_key text PRIMARY KEY,
  rule      text NOT NULL CHECK (rule IN ('nogo','caution','ignore')),
  buffer_m  numeric NOT NULL DEFAULT 0,             -- applied to point/line layers only
  note      text
);
CREATE TABLE IF NOT EXISTS mca.layer_catalog (     -- documentation: every osm_india table and its role
  table_name text PRIMARY KEY,
  role       text NOT NULL,
  used_for   text,
  note       text
);

-- ---------- runs and results ----------
CREATE TABLE IF NOT EXISTS mca.runs (
  run_id     bigserial PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now(),
  note       text,
  dem        text,
  params     jsonb,
  rates      jsonb
);
CREATE TABLE IF NOT EXISTS mca.manual_lines (
  line_id bigserial PRIMARY KEY,
  run_id  bigint NOT NULL REFERENCES mca.runs ON DELETE CASCADE,
  name    text NOT NULL,
  geom    geometry(LineString,4326) NOT NULL,
  UNIQUE (run_id, name)
);
CREATE INDEX IF NOT EXISTS manual_lines_geom_idx ON mca.manual_lines USING gist (geom);

CREATE TABLE IF NOT EXISTS mca.line_results (
  run_id bigint NOT NULL, line_id bigint NOT NULL REFERENCES mca.manual_lines ON DELETE CASCADE,
  length_m double precision, total_cr double precision, compliant boolean, rank int,
  cost jsonb, buildings_in_row bigint, building_footprint_m2 double precision,
  PRIMARY KEY (run_id, line_id)
);
CREATE TABLE IF NOT EXISTS mca.line_violations (
  id bigserial PRIMARY KEY, line_id bigint NOT NULL REFERENCES mca.manual_lines ON DELETE CASCADE,
  kind text, ch_from double precision, ch_to double precision, detail text
);
CREATE TABLE IF NOT EXISTS mca.line_structures (
  id bigserial PRIMARY KEY, line_id bigint NOT NULL REFERENCES mca.manual_lines ON DELETE CASCADE,
  type text, ch_from double precision, ch_to double precision, length_m double precision
);
CREATE TABLE IF NOT EXISTS mca.line_crossings (
  id bigserial PRIMARY KEY, line_id bigint NOT NULL REFERENCES mca.manual_lines ON DELETE CASCADE,
  kind text, chainage double precision, cost_cr double precision, note text
);
CREATE TABLE IF NOT EXISTS mca.line_cautions (
  id bigserial PRIMARY KEY, line_id bigint NOT NULL REFERENCES mca.manual_lines ON DELETE CASCADE,
  layer_key text, name text, ch_from double precision, ch_to double precision
);
