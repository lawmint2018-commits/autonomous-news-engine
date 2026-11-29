-- 0004_publish_fields.sql — Phase 8 (automatic publishing).
--
-- Adds the two columns the publisher writes; both are nullable, so
-- existing rows keep working:
--
-- * articles.published_url — the canonical public URL of the article
--   once published, e.g. https://usnews7.com/article/<slug>/.
--   NULL until the article is published. The idempotency check in
--   publishing_engine reads this column first.
-- * articles.original_published_at — the publication date as stated
--   by the source (feed / page metadata), preserved when the
--   publisher overwrites articles.published_at with the time the
--   article went live on this site. The site generator shows this
--   value as the "original publication date" (spec section 19).
--
-- No CHECK-constraint change: the Phase 8 brief names "reviewed" as
-- an acceptable pre-publish status, but the articles CHECK holds the
-- Phase 2 enum, which has no "reviewed" value; adding one would need
-- a full table rebuild (articles has six child tables with foreign
-- keys). The reviewed/approved state in this schema is "ready",
-- which publish_article accepts alongside "extracted" — see
-- PHASE8-REPORT.md §2. If the owner wants a literal "reviewed"
-- status value, that is a separate migration decision.
--
-- Apply with: python -m backend.app.migrate migrate

ALTER TABLE articles ADD COLUMN published_url VARCHAR(2048);

ALTER TABLE articles ADD COLUMN original_published_at DATETIME;
