-- 0010: Big-four poll interval 15 -> 5 minutes (Phase 25, owner order
-- 2026-12-01: 10-minute sync bar). The eight continuously monitored
-- feeds (BBC News, BBC World, BBC Technology, CNN Top Stories,
-- The Guardian World, The Guardian US, The Guardian Technology,
-- Al Jazeera) must be checked every cycle, not every other cycle:
-- with a 15-minute interval and a ~10-minute cycle cadence each
-- source was only due every other cycle, so a story listed in a
-- feed waited up to ~20 minutes just to be discovered (measured
-- feed latency averaged ~14 minutes, most of it poll wait).
-- At 5 minutes the sources are due every cycle (the cycle gap is
-- ~6 minutes). Idempotent: re-applying sets the same values.
UPDATE sources SET collection_interval_minutes = 5
WHERE name IN ('BBC News', 'BBC World', 'BBC Technology',
               'CNN Top Stories', 'The Guardian World', 'The Guardian US',
               'The Guardian Technology', 'Al Jazeera');
