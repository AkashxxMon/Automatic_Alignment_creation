ALTER TABLE mca.line_crossings ADD COLUMN IF NOT EXISTS weight double precision;   -- HT voltage weight 0..1 (min-max)
