-- Migration (idempotent): monument distance tiers, constraint priority, line_cautions.priority.
ALTER TABLE mca.constraint_class ADD COLUMN IF NOT EXISTS priority int;      -- 1 = most important ... 9 = lowest
ALTER TABLE mca.line_cautions    ADD COLUMN IF NOT EXISTS priority int;
ALTER TABLE mca.constraint_class DROP CONSTRAINT IF EXISTS constraint_class_rule_check;
ALTER TABLE mca.constraint_class ADD CONSTRAINT constraint_class_rule_check CHECK (rule IN ('nogo','caution','ignore','tiered'));

-- Distance tiers around monuments (user instruction: 100 m critical, 200 m semi, 300 m lowest).
-- No document in the project gives monument buffers; the ASI data itself carries 100 m (prohibited) / 300 m (regulated).
CREATE TABLE IF NOT EXISTS mca.heritage_tier (
  tier text PRIMARY KEY, max_dist_m numeric NOT NULL, rule text NOT NULL CHECK (rule IN ('nogo','caution')), note text);
INSERT INTO mca.heritage_tier(tier,max_dist_m,rule,note) VALUES
 ('critical',100,'nogo','within 100 m: hard barrier (matches ASI prohibited zone)'),
 ('semi',200,'caution','100-200 m'),
 ('lowest',300,'caution','200-300 m (matches ASI regulated limit)')
ON CONFLICT DO NOTHING;

-- monument layers use the tiers (only while still on their original seed values)
UPDATE mca.constraint_class SET rule='tiered', buffer_m=300, note='distance tiers: see mca.heritage_tier'
WHERE layer_key IN ('heritage:asi_monument','heritage:soi_monument','heritage:fort') AND rule='caution' AND buffer_m < 300;

-- priority (only fills blanks, so manual edits survive)
UPDATE mca.constraint_class SET priority = CASE
  WHEN layer_key IN ('wildlife:tiger_reserve','asi:protected','asi:prohibited') THEN 1
  WHEN layer_key IN ('heritage:asi_monument','heritage:soi_monument','heritage:fort','asi:regulated','asi:unknown') THEN 2
  WHEN layer_key IN ('wildlife:corridor','eco_sensitive') THEN 3
  WHEN layer_key = 'forest' THEN 4
  WHEN layer_key LIKE 'mining:%' THEN 5
  WHEN layer_key = 'religious_place' THEN 9           -- LOWEST priority (user instruction)
  ELSE 6 END
WHERE priority IS NULL;
