-- 0002_phase4_discovery.sql — Phase 4 (article discovery / dedup).
--
-- Adds the columns Phase 4 needs; existing rows keep working because
-- every new column is nullable:
--
-- * articles.public_id — stable internal ID (uuid4 hex, 32 chars),
--   assigned at discovery. Unique where present (unique index, not a
--   table constraint, so the pre-Phase-4 rows with NULL are unaffected).
-- * stories.first_seen / stories.last_seen — earliest / latest
--   publication-or-discovery time among the grouped articles.
--
-- NORMALISATION STABILITY RULE (see PHASE4-REPORT.md §2): the stored
-- canonical URLs and fingerprints in `articles` depend on the Phase 4
-- URL normaliser being stable. If the normaliser ever changes, this
-- migration pattern is the model: ship the normaliser change together
-- with a migration that rewrites the stored canonical_url /
-- normalized_url / fingerprint values — never change the normaliser
-- alone, or dedup silently re-discovers articles (as happened in
-- Phase 3 with BBC at_* params).
--
-- Apply with: python -m backend.app.migrate migrate

ALTER TABLE articles ADD COLUMN public_id VARCHAR(32);

CREATE UNIQUE INDEX ix_articles_public_id ON articles (public_id);

ALTER TABLE stories ADD COLUMN first_seen DATETIME;

ALTER TABLE stories ADD COLUMN last_seen DATETIME;
