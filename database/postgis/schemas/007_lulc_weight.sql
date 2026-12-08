-- Land-use weights for the Bhuvan SISDP Phase 2 LULC layer (osm_india.bhuvan_sisdp_phase2_lulc_10k_2016_2019).
-- The layer itself is NOT changed; the class decoding lives in src/common/lulc.py. Idempotent.
-- key: 2 characters = L1 group (AL, BU, FR ...), 4 = group + type (BUUR ...), 8 = one class (BURUHD01). The longest match wins.
CREATE TABLE IF NOT EXISTS mca.lulc_weight (
  key    text PRIMARY KEY CHECK (length(key) IN (2, 4, 8)),
  rule   text NOT NULL CHECK (rule IN ('weight','caution','nogo','ignore')),
  weight numeric NOT NULL DEFAULT 1 CHECK (weight >= 1),
  status text NOT NULL DEFAULT 'placeholder' CHECK (status IN ('placeholder','confirmed')),
  note   text
);
INSERT INTO mca.layer_catalog(table_name,role,used_for,note) VALUES
 ('bhuvan_sisdp_phase2_lulc_10k_2016_2019','used','land-use weights in route generation + forest/other nogo/caution (mca.lulc_weight)','34.7M polygons; codes decoded in src/common/lulc.py')
ON CONFLICT DO NOTHING;
