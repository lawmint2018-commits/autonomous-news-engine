-- 0008_mode_c_publishers.sql
--
-- Owner order 2026-11-29: every article must be readable in full
-- on usnews7.com with its image. Publisher (commercial) stories
-- are no longer excerpt-only link-outs (Mode B) — they become full
-- independent articles in our own words (Mode C), written by the
-- rule-based writer in backend/app/services/content_processor.py
-- from the extracted source text at extraction time.
--
-- This migration flips every ACTIVE source that does not allow
-- full-text republication (permission_full_text = 0) to
-- publication_rules.content_mode = "C". The condition is on the
-- live row values, not a slug list, so it adapts to whichever DB
-- it runs on (a source disabled by a later migration is simply
-- not flipped here; the seed sets C for every non-full-text
-- registry spec, so a re-seed converges the rest).
--
-- json_set() preserves every other key in publication_rules (e.g.
-- the "verification" record written by the seed), and the update
-- is idempotent: re-running it sets the same value again.
--
-- TRAP (found 2026-11-30 while validating the reprocess on a DB
-- copy): the sources table stores publication_rules through
-- SQLAlchemy's JSON column, which serialises Python None as the
-- literal TEXT 'null' — 53 of the 55 live sources hold 'null',
-- not SQL NULL and not '{}'. A plain
-- json_set(COALESCE(publication_rules, '{}'), ...) is a silent
-- no-op on those rows: json_set('null', '$.content_mode', 'C')
-- returns 'null' unchanged, so the flip would record 0008 as
-- applied while flipping nothing. The CASE below treats any
-- non-object value ('null' text, SQL NULL, invalid JSON) as '{}'
-- first, so the flip lands on every matching row. json_type()
-- returns 'object' only for a real JSON object, NULL for SQL
-- NULL / invalid JSON, and 'null' for the literal 'null' text.
--
-- Mode C is enforced at publish time by
-- publishing_engine.publish_gate (a Mode B article reaching
-- publish_article is refused with
-- mode_b_excerpt_only_not_publishable) and at deploy time by
-- sitegen.verify_published_articles, so the flip here and the
-- gate together make excerpt-only publishing impossible.
-- The 24 already-published Mode B articles are converted by
-- scripts/reprocess_mode_c.py (re-fetch through extract_article,
-- which now routes to Mode C + the writer, then re-publish
-- through the same gate) — this migration does not touch them.

UPDATE sources
SET publication_rules = json_set(
        CASE WHEN json_type(publication_rules) = 'object'
             THEN publication_rules
             ELSE '{}' END,
        '$.content_mode', 'C')
WHERE permission_full_text = 0
  AND is_active = 1;
