-- 0005_source_feed_url_fixes.sql — source repair, 2026-11-29.
--
-- Fixes the registry rows the GitHub Actions runner proved broken in
-- collect cycle 2026-11-29 14:46 UTC (data/last_cycle.json +
-- source_checks in data/ane.db: 17 failures of 50 checked, 5 never
-- checked). The seed (backend/app/seed_sources.py) carries the same
-- changes so a fresh database agrees; this migration is what moves
-- the RUNNER's database, because the collect cycle runs migrations
-- (Step 0) but never re-runs the seed.
--
-- 1. Six feed URLs replaced with the publisher's CURRENT feed URL,
--    each verified live (parseable feed XML with fresh items) on
--    2026-11-29 before this change:
--    * fbi-news  -> https://www.fbi.gov/news/press-releases/RSS
--      (newest item 2026-11-25)
--    * ftc-news  -> https://www.ftc.gov/feeds/press-release.xml
--      (newest item 2026-11-25)
--    * nih-news  -> https://www.nih.gov/news-releases/feed.xml
--      (newest item 2026-11-24)
--    * usgs-news -> https://www.usgs.gov/news/all/feed
--      (newest item 2026-11-25)
--    * dol-news  -> https://www.dol.gov/rss/releases.xml
--      (newest item 2026-11-25; DOL's own /rss page confirms it)
--    * usda-news -> https://www.usda.gov/rss/latest-releases.xml
--      (USDA's current feed path; CAVEAT: the only copy fetched
--      before this change was crawled 2026-07-20, so freshness is
--      unproven — the next runner cycle adjudicates: if the feed
--      serves only July items it must be disabled instead.)
--
-- 2. Nine sources disabled (is_active = 0): the publisher offers no
--    working public RSS/Atom feed any more, so leaving the row active
--    burns a fetch slot every cycle on a certain failure:
--    * epa-news      — feed URL 404s; email subscriptions only now.
--    * hud-news      — feed URL 404s; redesigned site has no RSS.
--    * us-state-dept — feed returns "Technical Difficulties…
--      forbidden"; no RSS on the current site.
--    * treasury-news — feed URL 404s; no current RSS URL found.
--    * reuters-world — Reuters discontinued public RSS (June 2020);
--      runner got HTTP 401.
--    * ap-top-news   — AP's own RSS 403s behind a bot check.
--    * cnn-top-stories — feed frozen, newest item Aug 2024.
--    * the-independent — no working public RSS feed.
--    * usa-today     — rssfeeds.usatoday.com redirects to homepage.
--    Disabled rows keep their articles, checks and permission rows;
--    re-enabling is one UPDATE away if a feed reappears.
--
-- 3. NOT changed here (left for the next cycles to adjudicate):
--    hhs-news, politico, un-news — URLs verified current, runner
--    failures were server-side blocks (403 / 404-gated), not wrong
--    URLs. The Independent / AP / Reuters / CNN / USA Today Google
--    News site: feeds were NOT used: news.google.com could not be
--    verified live from this environment (domain blocked by policy),
--    and no replacement goes in unverified.
--
-- All statements are idempotent UPDATEs keyed by slug; re-running
-- this migration (it is ledgered, so it runs once) changes nothing.
-- Apply with: python -m backend.app.migrate migrate

UPDATE sources SET feed_url = 'https://www.fbi.gov/news/press-releases/RSS'
  WHERE slug = 'fbi-news';

UPDATE sources SET feed_url = 'https://www.ftc.gov/feeds/press-release.xml'
  WHERE slug = 'ftc-news';

UPDATE sources SET feed_url = 'https://www.nih.gov/news-releases/feed.xml'
  WHERE slug = 'nih-news';

UPDATE sources SET feed_url = 'https://www.usgs.gov/news/all/feed'
  WHERE slug = 'usgs-news';

UPDATE sources SET feed_url = 'https://www.dol.gov/rss/releases.xml'
  WHERE slug = 'dol-news';

UPDATE sources SET feed_url = 'https://www.usda.gov/rss/latest-releases.xml'
  WHERE slug = 'usda-news';

UPDATE sources SET is_active = 0
  WHERE slug IN ('epa-news', 'hud-news', 'us-state-dept',
                 'treasury-news', 'reuters-world', 'ap-top-news',
                 'cnn-top-stories', 'the-independent', 'usa-today');
