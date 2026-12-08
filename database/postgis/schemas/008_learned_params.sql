-- Learned generator weights (see ml_from_landxml.md). Idempotent.
-- A profile is one set of gen_* weights learned from the DFCC LandXML designs (A-v1, A-v2, B-v1 ...).
-- Only gen_* keys may be stored: engineering parameters, rates and rules are fixed and never learned.
-- mca.params is never changed by training; a run uses a profile's values as overrides on top of mca.params.
CREATE TABLE IF NOT EXISTS mca.learned_profile (
  profile      text PRIMARY KEY,                       -- e.g. 'A-v1'
  goal         text NOT NULL CHECK (goal IN ('A','B')),  -- A = reproduce the engineer, B = beat the engineer on cost
  base_profile text REFERENCES mca.learned_profile,     -- profile training started from (NULL = mca.params)
  method       text NOT NULL,                          -- 'cmaes', 'irl-maxmargin', ...
  train_routes text[] NOT NULL,                        -- route ids used for training (e.g. 'P1/1A-1C')
  test_routes  text[] NOT NULL,                        -- held-out route ids (split by package, never random)
  metrics      jsonb,                                  -- held-out Frechet / overlap / cost / violations
  created_at   timestamptz NOT NULL DEFAULT now(),
  note         text
);
CREATE TABLE IF NOT EXISTS mca.params_learned (
  profile text  NOT NULL REFERENCES mca.learned_profile ON DELETE CASCADE,
  key     text  NOT NULL REFERENCES mca.params(key) CHECK (key LIKE 'gen\_%'),
  value   jsonb NOT NULL,
  PRIMARY KEY (profile, key)
);
