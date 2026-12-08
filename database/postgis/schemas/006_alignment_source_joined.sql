-- Migration (idempotent): alignments made by joining fragments have source 'joined'.
ALTER TABLE mca.alignments DROP CONSTRAINT IF EXISTS alignments_source_check;
ALTER TABLE mca.alignments ADD CONSTRAINT alignments_source_check CHECK (source IN ('drawn','imported','generated','joined'));
