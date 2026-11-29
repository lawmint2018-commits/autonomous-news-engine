-- 0007_source_repairs_round2.sql — source repair, round 2, 2026-11-29.
--
-- Follows collect cycle 2026-11-29 16:33 UTC — the first cycle that
-- ran with migrations 0005+0006 applied (47 checked, 40 ok, 7
-- failed, 8 discovered, 8 published; never_checked back to 0).
--
-- 1. One feed URL replaced (verified live 2026-11-29 16:39 UTC,
--    parseable feed XML, newest item 29 Nov 2026 16:21 GMT):
--    * europarl-news -> https://www.europarl.europa.eu/rss/doc/press-releases/en.xml
--      (the old /rss/doc/en.xml 404s; this is the Parliament's own
--      "Press releases - All" feed from its RSS page.)
--
-- 2. Five sources disabled (is_active = 0). Each failed on every
--    runner cycle that checked it (4 cycles for the first three, 1
--    cycle for the last two — their first-ever checks, after the
--    starvation fix let them be reached at all):
--    * un-news       — all-news feed 404s on all 4 cycles. The
--      per-topic feeds work, but swapping "UN News (all)" for one
--      topic would misrepresent the source; disable, don't narrow.
--    * hhs-news      — HTTP 403 on all 4 cycles; URL verified live
--      and current, so this is a runner-IP block, not a wrong URL.
--    * politico      — HTTP 403 on all 4 cycles; same: URL current
--      (corroborated by fresh mirrors), runner blocked.
--    * usda-news     — HTTP 403 on all 4 cycles, on BOTH the old
--      URL and the 0005 replacement (USDA blocks the runner).
--    * wikinews      — Special:NewsFeed 404s (both the plain and
--      the parameterized form); broken since Aug 2024 per the
--      Wikinews Talk page. No working feed exists.
--    Disabled rows keep articles, checks and permission rows;
--    re-enabling is one UPDATE away if a feed reappears or a block
--    lifts (precedent: the-independent, migration 0006 — it flips
--    between 429 and HTTP 200 with 100 items, so it stays active).
--
-- 3. NOT changed here: the-independent (429, transient — it
--    recovered once already, 15:12 UTC, 100 items).
--
-- All statements are idempotent UPDATEs keyed by slug.
-- Apply with: python -m backend.app.migrate migrate

UPDATE sources SET feed_url = 'https://www.europarl.europa.eu/rss/doc/press-releases/en.xml'
  WHERE slug = 'europarl-news';

UPDATE sources SET is_active = 0
  WHERE slug IN ('un-news', 'hhs-news', 'politico', 'usda-news',
                 'wikinews');
