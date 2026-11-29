# PHASE 3 — SOURCE MONITORING
## Autonomous News Intelligence, Collection and Publishing Engine
**Working slug:** `autonomous-news-engine` · **Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T3.1–T3.18, all pass — see §6)

Phase 2 is the source of truth for the models, config, and migration
runner; Phase 3 builds on them unchanged (no model or migration
changes were needed). No Zoho Catalyst anywhere. Zero budget, nothing
paid. Every test below was executed; none is reported as passed
without running.

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/feed_parser.py` | ~480 | feedparser primary + native-XML fallback; RSS 2.0 / Atom / RDF 1.0 / Media RSS; date parsing across formats; dedup within a feed; URL normalisation (tracking params stripped); never raises on a malformed feed |
| `backend/app/services/feed_fetcher.py` | ~420 | httpx fetcher: pooled clients, per-source timeout, manual redirect following (max 5, SSRF re-checked per hop), conditional requests (ETag + Last-Modified, 304 = not modified), bounded retries (max 2, 5xx/timeout only; 429 honours Retry-After), honest User-Agent, mandatory SSRF protection |
| `backend/app/services/source_manager.py` | ~250 | Source CRUD (add/edit/disable/enable/delete — delete refuses a source with articles), `test_feed` (fetch + parse, no inserts), list-with-health, `due_sources(now)` |
| `backend/app/services/feed_monitor.py` | ~400 | One collection cycle: due sources (bounded by `max_feeds_per_run`), fetch → parse → dedup by (source_id, canonical_url) + fingerprint → insert NEW as `discovered` with content mode from source permissions → enqueue `extract` job per new article → per-source `source_checks` row + source health update → cycle summary in `system_logs`; `--dry-run` writes nothing; per-run new-article budget (`max_new_articles_per_run`, default 8) enforced |
| `backend/app/seed_sources.py` | ~600 | Registry of 55 sources with honest permission flags; idempotent upsert; `--verify` (default) fetches every feed and records the result; `--no-verify` for offline use; `--report-only` prints the stored table |
| `backend/tests/test_phase3.py` | ~700 | 38 pytest tests, IDs T3.1–T3.18 |
| `backend/requirements.txt` | — | Added `feedparser==6.0.11`, `httpx==0.28.1` (installed and verified in the clean venv) |

Config naming note: the task text says the cycle is bounded by config
`max_feeds_per_cycle`; the Phase 2 config names that setting
`max_feeds_per_run` (default 50). The monitor uses
`settings.max_feeds_per_run` — same bound, existing name, not renamed.

Conditional-request storage: ETag / Last-Modified are stored on the
source row in `extraction_rules` (`etag` / `last_modified` keys) — no
schema change was needed, and the values survive across runs.

---

## 2. Verified source table

Seeded 2026-11-29, verified by real fetches from this VM (second run,
after 6 feed URLs were corrected — see §5). `data/seed_verification.json`
holds the machine-readable record for every source; each source row also
carries its verification in `publication_rules.verification`.

**Counts: 55 sources total — 35 verified, 20 `unverified_vm`, 1,282 items
found across the verified feeds. Mode A (full text allowed): 24 sources.
Mode B (headline + excerpt + link only): 31 sources.**

Status meanings: `verified` = the feed returned parseable XML with
items. `unverified_vm` = the feed could NOT be validated from this VM —
per the Phase 1 rule (§5.6) this is NOT evidence the feed is dead; the
exact error is recorded and the source is re-checked from a GitHub
Actions runner in Phase 12. No source is marked `verified` without a
real fetch.

| Source | Feed URL | Format | Items | Mode | Status |
|---|---|---|---|---|---|
| BBC News | https://feeds.bbci.co.uk/news/rss.xml | rss | 30 | B | verified |
| BBC World | https://feeds.bbci.co.uk/news/world/rss.xml | rss | 21 | B | verified |
| BBC Technology | https://feeds.bbci.co.uk/news/technology/rss.xml | rss | 21 | B | verified |
| Reuters World | https://www.reuters.com/world/rss | — | 0 | B | unverified_vm |
| AP Top News | https://apnews.com/hub/ap-top-news?output=1 | — | 0 | B | unverified_vm |
| NPR News | https://feeds.npr.org/1001/rss.xml | rss | 10 | B | verified |
| NPR World | https://feeds.npr.org/1004/rss.xml | rss | 10 | B | verified |
| CBS News | https://www.cbsnews.com/latest/rss/main | rss | 30 | B | verified |
| NBC News | https://feeds.nbcnews.com/nbcnews/public/news | rss | 19 | B | verified |
| ABC News | https://abcnews.go.com/abcnews/topstories | rss | 25 | B | verified |
| Fox News | https://moxie.foxnews.com/google-publisher/latest.xml | rss | 25 | B | verified |
| CNN Top Stories | https://rss.cnn.com/rss/edition.rss | — | 0 | B | unverified_vm |
| The Guardian World | https://www.theguardian.com/world/rss | rss | 45 | B | verified |
| The Guardian US | https://www.theguardian.com/us/rss | rss | 127 | B | verified |
| The Guardian Technology | https://www.theguardian.com/uk/technology/rss | rss | 32 | B | verified |
| Al Jazeera | https://www.aljazeera.com/xml/rss/all.xml | rss | 25 | B | verified |
| Sky News | https://feeds.skynews.com/feeds/rss/home.xml | rss | 10 | B | verified |
| DW Top Stories | https://rss.dw.com/rdf/rss-en-all | rdf | 144 | B | verified |
| DW World | https://rss.dw.com/rdf/rss-en-world | rdf | 11 | B | verified |
| France 24 | https://www.france24.com/en/rss | — | 0 | B | unverified_vm |
| Euronews | https://www.euronews.com/rss?format=mrss | — | 0 | B | unverified_vm |
| Politico | https://www.politico.com/rss/politicopicks.xml | — | 0 | B | unverified_vm |
| USA Today | https://rssfeeds.usatoday.com/usatoday-NewsTopStories | unknown | 0 | B | unverified_vm |
| ABC Australia | https://www.abc.net.au/news/feed/51120/rss.xml | rss | 25 | B | verified |
| The Hindu | https://www.thehindu.com/news/national/feeder/default.rss | rss | 60 | B | verified |
| The Independent | https://www.independent.co.uk/rss | rss | 100 | B | verified |
| ScienceDaily | https://www.sciencedaily.com/rss/top/science.xml | rss | 60 | B | verified |
| Phys.org | https://phys.org/rss-feed/ | rss | 30 | B | verified |
| MIT News | https://news.mit.edu/rss/topic/all | rss | 50 | B | verified |
| UN News | https://news.un.org/feed/subscribe/en/news/all/rss.xml | rss | 30 | B | verified |
| WHO News | https://www.who.int/rss-feeds/news-english.xml | rss | 83 | B | verified |
| White House | https://www.whitehouse.gov/news/feed/ | rss | 30 | A | verified |
| NASA Breaking News | https://www.nasa.gov/rss/dyn/breaking_news.rss | rss | 10 | A | verified |
| NASA Image of the Day | https://www.nasa.gov/rss/dyn/lg_image_of_the_day.rss | rss | 60 | A | verified |
| US State Department | https://www.state.gov/feed/ | — | 0 | A | unverified_vm |
| CDC Newsroom | https://tools.cdc.gov/api/v2/resources/media/316422.rss | rss | 20 | A | verified |
| NIH News Releases | https://www.nih.gov/news-events/news-releases/feed | — | 0 | A | unverified_vm |
| NOAA News | https://www.noaa.gov/rss.xml | rss | 10 | A | verified |
| USGS News | https://www.usgs.gov/news/rss.xml | — | 0 | A | unverified_vm |
| SEC Press Releases | https://www.sec.gov/news/pressreleases.rss | rss | 25 | A | verified |
| US Department of Labor | https://www.dol.gov/newsroom/releases/rss | — | 0 | A | unverified_vm |
| US Treasury | https://home.treasury.gov/news/press-releases/rss | — | 0 | A | unverified_vm |
| HHS News | https://www.hhs.gov/rss/news.xml | — | 0 | A | unverified_vm |
| USDA News | https://www.usda.gov/rss/news.xml | — | 0 | A | unverified_vm |
| CISA News | https://www.cisa.gov/rss.xml | rss | 10 | A | verified |
| HUD Press Releases | https://www.hud.gov/rss/press_releases | — | 0 | A | unverified_vm |
| EPA News Releases | https://www.epa.gov/newsreleases/rss.xml | — | 0 | A | unverified_vm |
| US Department of Energy | https://www.energy.gov/rss/news | rss | 10 | A | verified |
| FTC News | https://www.ftc.gov/news-events/news/rss | — | 0 | A | unverified_vm |
| FBI News | https://www.fbi.gov/feeds/fbi-news | — | 0 | A | unverified_vm |
| European Parliament News | https://www.europarl.europa.eu/rss/doc/en.xml | — | 0 | A | unverified_vm |
| The Conversation | https://theconversation.com/global/articles.atom | atom | 49 | A | verified |
| ProPublica | https://www.propublica.org/feeds/propublica/main | rss | 20 | A | verified |
| Global Voices | https://globalvoices.org/feed/ | rss | 15 | A | verified |
| Wikinews | https://en.wikinews.org/w/index.php?title=Special:NewsFeed&feed=atom | — | 0 | A | unverified_vm |

### The 20 `unverified_vm` sources — exact errors (from this VM)

| Source | HTTP | Exact error |
|---|---|---|
| Reuters World | 401 | HTTP 401 (client error, not retried) |
| AP Top News | — | transport error: peer closed connection without sending complete message body (incomplete chunked read) |
| CNN Top Stories | — | transport error: Server disconnected without sending a response. |
| France 24 | — | SSRF check refused: DNS resolution failed ([Errno -5] No address associated with hostname) — VM DNS flakiness; the same host returned a server 403 on the first run |
| Euronews | — | Same DNS failure as France 24 (first run: server 403) |
| Politico | — | transport error: Server disconnected without sending a response. (first run: HTTP 403) |
| USA Today | 200 | HTTP 200 but the body is not XML (bot-wall HTML): feedparser syntax error, native fallback ParseError |
| US State Department | 403 | HTTP 403 (VM egress) |
| NIH News Releases | 403 | HTTP 403 (VM egress) |
| USGS News | 404 | HTTP 404 (feed not found) — the URL may be wrong; alternates tried (`/rss.xml` → 403, `/rss` → 404) |
| US Department of Labor | 403 | HTTP 403 (VM egress) |
| US Treasury | — | timeout after 3 attempts (read timed out) |
| HHS News | 403 | HTTP 403 (VM egress) |
| USDA News | 403 | HTTP 403 (VM egress) |
| HUD Press Releases | 404 | HTTP 404 — alternates tried (`/news/rss`, `/rss/news` → 404) |
| EPA News Releases | 404 | HTTP 404 — alternate (`/newsreleases/search/rss`) returned HTTP 202 with no content |
| FTC News | 404 | HTTP 404 — the alternate path returns HTTP 200 but serves an HTML page, not a feed |
| FBI News | 404 | HTTP 404 — alternates tried (`/news/rss.xml` → 403, `/feeds/fbi-press-releases.xml` → 404) |
| European Parliament News | 404 | HTTP 404 — alternate (`/news/en/rss`) → 403 |
| Wikinews | 404 | HTTP 404 — two further Special:NewsFeed URL forms also 404 |

Note the VM flakiness between the two seed runs: Guardian Technology,
DW World and DOE flipped from failing to verified with no code change,
and France 24 / Euronews flipped the other way (403 → DNS failure).
That is exactly why these are `unverified_vm`, not `failed`.

### Permission basis (honest, per source)

* **Mode A, public_domain (20 US federal sources):** White House, NASA
  ×2, State Dept, CDC, NIH, NOAA, USGS, SEC, DOL, Treasury, HHS, USDA,
  CISA, HUD, EPA, DOE, FTC, FBI. US federal government works are public
  domain. European Parliament is also Mode A (EU institution press
  material, reusable with attribution).
* **Mode A, CC (4):** The Conversation (CC BY-ND — verbatim only),
  ProPublica (CC BY-NC-ND — verbatim, non-commercial), Global Voices
  (CC BY 3.0), Wikinews (CC BY 2.5).
* **Mode B only (31):** all commercial publishers, plus MIT News, UN
  News and WHO News whose licence scope for news text was not verified
  (deliberately conservative — Mode B until checked), and ABC Australia
  (public broadcaster, no CC licence on news text).

---

## 3. Cycle behaviour (live, against `data/ane.db`)

CLI: `python -m backend.app.services.feed_monitor --db data/ane.db
[--dry-run] [--max-feeds N]`.

| Run | What happened |
|---|---|
| Dry-run, `--max-feeds 3` | 3 sources checked, 72 items found, 8 new articles, 8 jobs enqueued (reported), 64 skipped (per-run cap), 0 failed, 3,177 ms. **Zero writes verified**: articles/jobs/checks all still 0 afterwards (T3.15 proves the same on a tmp DB). |
| Real cycle, `--max-feeds 5` | 5 sources checked, 72 items found, **8 new articles inserted** (all BBC, Mode B, status `discovered`), **8 `extract` jobs enqueued** (priority `normal`), 5 `source_checks` rows, 1 `system_logs` cycle summary, 2 failed (Reuters 401, AP transport error — recorded per source, cycle continued), 4,797 ms. |
| Second cycle, all 50 due sources (simulated +16 min) | 50 checked, 33 ok, 17 failed, **8 further new articles** (see the normalisation note below), 0 not-modified — BBC sends no ETag/Last-Modified, so no 304 was observed live; conditional behaviour is proven by T3.9 with a stub server. Total `source_checks` now 55 (ok 36 / error 13 / blocked 5 / timeout 1). Took 147 s, dominated by slow/timeout feeds — inside the ~4-minute Actions budget but the slowest part of a run. |

**Normalisation lesson (found live, fixed, data cleaned):** the first
cycle inserted BBC articles whose canonical URLs still carried
`at_medium=RSS&at_campaign=rss`. Adding BBC's `at_*` params to the
strip list afterwards changed the canonical form, so the second cycle
saw the same 8 stories as new (different canonical URL + fingerprint)
and inserted 8 duplicates. The 8 stale-form rows (and their 8 jobs)
were deleted; the DB now holds exactly the 8 clean-form articles with
8 jobs. Rule going forward: **never change URL normalisation without a
migration of the stored canonical URLs/fingerprints** — dedup depends
on the normal form being stable.

---

## 4. SSRF evidence

`check_url_safe()` resolves the hostname and checks **every** returned
IP before any fetch; redirects are followed manually (max 5) and the
destination host is re-checked on every hop. Blocked: loopback
(127/8, ::1), RFC 1918 private (10/8, 172.16/12, 192.168/16),
link-local 169.254/16 (including cloud metadata 169.254.169.254),
multicast, unspecified, documentation/test nets, reserved space, and
non-http(s) schemes. A refused URL is never fetched — the fetcher
reports the refusal in `FetchResult.error` (and `check_url_safe`
raises `SSRFBlockedError` for callers that want a hard refusal).

Tested (T3.8, 13 parametrised cases, each also through the fetcher):
`localhost`, `localhost:8000`, `127.0.0.1`, `127.0.0.1:9000`,
`10.0.0.5`, `10.255.255.1`, `172.16.0.9`, `192.168.1.1`,
`192.168.0.100:8080`, `169.254.169.254/latest/meta-data/`,
`169.254.1.2`, `[::1]`, `ftp://example.com/feed.xml` — all refused
before any fetch (fetcher result: `http_status=None`, empty body).
Public hosts (`feeds.bbci.co.uk`, `www.example.com`) pass (T3.8b).

Deliberate scope decision: the check does **not** use
`ip.is_private`, because that also covers CGNAT/benchmark ranges
(100.64/10, 198.18/15) — and this VM's egress proxy legitimately
resolves public hosts into 198.18/15, which would have blocked every
real feed. The forbidden set is an explicit list (loopback, RFC 1918,
link-local, multicast, unspecified, documentation/test nets, reserved)
— exactly the set the task mandates, nothing broader.

---

## 5. VM quirks found and worked around (recorded for later phases)

1. **httpx 0.28 crashes on this VM's `NO_PROXY` env var** (it contains
   bracketed IPv6 entries like `[::1]`; httpx's URLPattern raises
   `InvalidURL: Invalid port: ':1]'` at client construction). The
   fetcher therefore builds clients with `trust_env=False` and wires
   the proxy explicitly (one proxied client, one direct client for
   no_proxy hosts). No proxy credentials are logged.
2. **Egress proxy MITMs TLS** with a self-signed chain. The fetcher
   builds its SSL context from the system defaults plus the VM's
   egress CA (`/usr/local/share/ca-certificates/hatch-egress-ca.crt`)
   when present; on a GitHub Actions runner the file does not exist
   and the default context is used. Verification is never disabled.
3. **feedparser maps `dc:date` (RDF) onto `updated`, not `published`**,
   and reports RDF 1.0's version as `"rss10"`. The parser handles
   both (published falls back to updated; `"rss10"` → format `rdf`).
4. **feedparser recovers empty shell items from broken XML** (an item
   with no title/link/guid). The parser drops such items with a warning.
5. **Six seed URLs were wrong on first attempt and were corrected
   from live probes:** ABC News (`/abcnews/topstories`, no `/rss`),
   Guardian US (`/us/rss`), The Independent (`/rss`), WHO
   (`/rss-feeds/news-english.xml`), White House (`/news/feed/`),
   CISA (`/rss.xml`). All six verified after correction.

---

## 6. Phase 3 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase3-venv`, Python 3.12.3) with only
pytest 9.2.0, SQLAlchemy 2.1.9, feedparser 6.0.11, httpx 0.28.1
installed. Final run 2026-11-29: **47 passed in 1.76 s** (38 Phase 3
+ 9 Phase 2 regression). First run failed 5 tests on test/production
code bugs only (RDF version string, MockTransport vs proxy, a
zero-backoff config rejection, the empty-item shell); all were fixed
in code, not by weakening assertions.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T3.1 | Parser: RSS 2.0 (entities, dates, author, categories, Media RSS image, duplicate GUID dropped) | 0.01 s | 2 items, duplicate warning recorded | PASS |
| T3.2 | Parser: Atom (canonical link, published/updated, author, category) | <0.01 s | 1 item, all fields correct | PASS |
| T3.3 | Parser: RDF 1.0 (`dc:date` → published) | <0.01 s | 1 item, format `rdf`, date correct | PASS |
| T3.4 | Parser: Media RSS (largest media:content wins; enclosure fallback) | <0.01 s | big.jpg chosen; enclosure used when no media:content | PASS |
| T3.5 | Parser: missing titles/descriptions/dates | <0.01 s | Dates None, empty title kept, no crash | PASS |
| T3.6 | Parser: bad XML, empty feed, empty RSS, non-XML | <0.01 s | 0 items + warnings every time, never raises | PASS |
| T3.7 | Date parsing across 7 formats (RFC 822, ISO 8601 ±zone, naive, bare date, asctime) | 0.01 s | All parse to the same UTC instant | PASS |
| T3.7b | Garbage/empty dates return None | <0.01 s | None, never raises | PASS |
| T3.8 | SSRF: 13 forbidden URLs refused before any fetch (localhost, 127.0.0.1, 10.x, 172.16.x, 192.168.x, 169.254.169.254, 169.254.1.2, [::1], ftp) | 0.03–0.06 s each | All refused; fetcher reports error, no body, no status | PASS |
| T3.8b | SSRF: public hosts pass the check | <0.01 s | bbc.co.uk / example.com pass | PASS |
| T3.9 | Conditional requests via MockTransport (200 with ETag/Last-Modified, then 304) | 0.03 s | 304 → not_modified, empty body, conditional headers sent | PASS |
| T3.10 | Retry policy: 500 retried (3 attempts), 404 once, 429 retried once | 0.12 s | Attempt counts 3 / 1 / 2 as specified | PASS |
| T3.11 | Source manager CRUD + delete guard | 0.10 s | Add/edit/disable/enable/list work; delete refuses a source with 1 article, allows one without | PASS |
| T3.12 | `test_feed` returns items + diagnostics, inserts nothing | 0.05 s | 2 items returned; 0 sources, 0 articles in DB | PASS |
| T3.13 | Monitor cycle on tmp DB, 2 stub feeds | 0.06 s | 3 new articles (2 RSS + 1 Atom), 3 extract jobs, modes A/B per source permission; second run discovers 0 new | PASS |
| T3.14 | One bad feed does not stop the cycle | 0.04 s | 500 + malformed-XML + good feed: 1 article discovered, failures recorded per source | PASS |
| T3.15 | Dry-run writes nothing | 0.03 s | Reports 2 would-be articles; 0 articles/jobs/checks/logs in DB | PASS |
| T3.16 | Seed script idempotency (no network) | 0.20 s | First run 55 inserted; second run 0 inserted / 55 updated; no duplicate slugs | PASS |
| T3.17 | Live seed verification record exists and covers all 55 sources | <0.01 s | `data/seed_verification.json` covers every slug; verified rows have items > 0 | PASS |
| T3.18 | Per-run new-article budget cap (max 2) | 0.05 s | 3 new items → 2 inserted, 1 skipped-by-cap; next cycle picks it up | PASS |
| T2.1–T2.9 | Phase 2 regression suite (config, engine, migrations, constraints, indexes, schema match, concurrency) | 0.01–0.03 s each | All 9 pass unchanged | PASS |

**Total: 47 passed in 1.76 s** (final run).

---

## 7. Open points / decisions for the parent

1. **20 sources are `unverified_vm`** — they need the Phase 12
   GitHub Actions runner re-check before anyone calls them dead or
   fixes their URLs further. The 404s among them (USGS, HUD, EPA,
   FTC, FBI, Europarl, Wikinews) may be genuinely wrong URLs, but
   the VM's behaviour flipped between runs, so no URL was removed
   on VM evidence alone.
2. **Reuters (401) and AP/CNN (transport disconnects)** are the
   highest-value unverified commercial feeds; if the runner also
   fails them, alternate feed URLs (or a different ingestion path)
   will be needed in a later phase.
3. **No live 304 was observed** (BBC sends no ETag/Last-Modified);
   conditional requests are proven only by the stub test T3.9. If a
   later phase wants bandwidth savings, it should prefer sources
   that actually send validators.
4. **A full 50-source cycle takes ~147 s on this VM**, dominated by
   slow/failing feeds (3 attempts × 20 s timeouts). The Actions
   budget (~4 min/run) still fits, but a per-source timeout review
   may be worth it in a later phase.
5. **Normalisation stability rule** (see §3): any future change to
   URL normalisation must migrate stored canonical URLs and
   fingerprints, or dedup will silently re-discover articles.

**Phase 3 verdict: COMPLETE.** No phase-3 test failed on the final run.
The registry (55 sources, 35 verified from this VM), the fetcher with
SSRF protection, the parser, the source manager, and the collection
cycle are all built, tested, and proven live against the real database.
