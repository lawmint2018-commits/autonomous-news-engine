# Phase 12 Fix Report — headline updates (F1) + DNS-safe seeding (F2)

Date: 2026-11-29. Author: fix subagent (implementation + 9 fix tests);
coordinator verified the implementation, ran all tests, and fixed the
three follow-on failures the fix exposed. The fix subagent ended
without delivering a final report; this file was written by the
coordinator from the verified code, test files, and executed runs —
nothing in it is asserted without a run behind it.

## 1. Findings fixed (from PHASE12-REPORT.md §6)

### F1 — `discover()` ignored re-fetched headline changes
A feed item re-fetched with a changed headline returned
`exact_duplicate` and changed nothing: no update path existed for
feed-level headline changes. The Phase 12 acceptance matrix row
"Article updates" was PARTIAL on this gap.

**Fix** (`backend/app/services/article_discovery.py`, ~50 lines):
- An exact duplicate whose headline differs (beyond case/whitespace)
  now returns outcome `updated_headline`, updates the stored title
  and `updated_at`, re-computes the fingerprint (defined as the hash
  of normalised URL + normalised title, so it must track the
  headline), and writes one `article_versions` row
  (`extractor: headline_update`, evidence
  `{"headline_update": true, "old_headline": …, "new_headline": …}`).
- No new job is enqueued. The slug and `published_url` are never
  touched, so a published article keeps its public URL.
- Case/whitespace-only differences still return `exact_duplicate`.
- Dry-run mode reports `updated_headline` but writes nothing.

### F2 — seed aborted on a DNS failure
`seed_sources.py` aborted the whole 55-source seed when one host
failed DNS (France24: `getaddrinfo` / `[Errno -5]`), which is why
Phase 12's full suite stood at 272/273 on this VM (T3.16).

**Fix** (`backend/app/seed_sources.py`, `backend/app/services/source_manager.py`):
- A DNS-resolution failure during seeding now records that source as
  `unverified_vm` with the exact error (in the row's
  `publication_rules.verification` and in the returned verification
  list) and the seed continues through all 55 sources.
- The fallback is DNS-only: any other SSRF refusal still raises and
  aborts the seed, exactly as before (guard test T12F2.4 proves it).

## 2. Fix tests — 9/9 passed

File: `backend/tests/test_phase12_fix.py`. All local (tmp-file DBs,
real migrations, DNS failures mocked by patching the exact function
the Phase 11 validator calls — no dependence on this VM's DNS).
Run by the coordinator in a fresh venv: **9 passed in 1.51s**.

| ID | Description | Time | Outcome |
|----|-------------|------|---------|
| T12F1.1 | Headline change updates title + `updated_at`, writes 1 version row (`headline_update`, old → new), returns `updated_headline`, enqueues no job; fingerprint tracks new headline | 1.51s suite | PASS |
| T12F1.2 | Identical headline (incl. case/whitespace-only variant) → `exact_duplicate`, no version row, nothing changed | 1.51s suite | PASS |
| T12F1.3 | Headline change on a PUBLISHED article updates title but leaves slug + `published_url` untouched, status stays `published` | 1.51s suite | PASS |
| T12F1.4 | Re-discovering with the NEW headline after an update → `exact_duplicate`, no second version row | 1.51s suite | PASS |
| T12F1.5 | Dry-run headline change reports `updated_headline` but writes nothing | 1.51s suite | PASS |
| T12F2.1 | One unresolvable host (France24) does not abort the seed: 55/55 inserted, bad host's row exists | 1.51s suite | PASS |
| T12F2.2 | Unresolvable source's row carries `unverified_vm` with the exact DNS error; never `verified` or `failed` | 1.51s suite | PASS |
| T12F2.3 | Three bad hosts: seed still completes 55/55, exactly the 3 recorded as `unverified_vm` | 1.51s suite | PASS |
| T12F2.4 | Non-DNS SSRF refusal still raises and aborts the seed (guard) | 1.51s suite | PASS |

## 3. Follow-on fixes (found by the full-suite re-run)

The first full-suite re-run after the fix work came back **279
passed, 3 failed** (430.37s). All three failures were consequences
of the intentional F1 behaviour change or of a report file — not
production bugs. Each was fixed by the coordinator and re-verified:

| Failure | Cause | Fix |
|---------|-------|-----|
| T4.7 `test_T47_exact_duplicate_fingerprint_and_guid` | Test re-discovers the same publisher guid with a retitled headline and expected `exact_duplicate`; F1 now correctly returns `updated_headline` | Test updated to assert the new behaviour strongly: same article id, no new job, count 1, title updated, one `headline_update` version row with old → new headline. `ArticleVersion` added to imports. |
| T12.19 `test_update_synchronization` | This test documented the F1 gap itself ("the gap, recorded honestly") | Rewritten to assert the fix: Fetch 2 returns `updated_headline`, title updated, version 1 (`headline_update`), no new job. Version sequence after re-extraction is now `[1, 2, 3]` (headline_update with no body yet, then body v1, then body v2) — asserted explicitly; original body still preserved. |
| T11.4b `test_T11_4b_secrets_scan_allowlist_and_repo_clean` | `PHASE12-REPORT.md` line 272 quoted the literal fake token (`CLOUDFLARE_API_TOKEN=<value>`) that Phase 12's own F6 note describes. The report was written after Phase 12's suite run, so the scan never saw it until now. No real secret was ever involved — a fake test token. | Literal replaced with a non-assignment reference (no `=` form); the sentence still reads correctly. |

Re-run of the three tests: **3 passed in 1.65s**.

## 4. Full-suite re-verification — 282/282

Command (fresh venv, live tests enabled):
`ANE_RUN_LIVE=1 pytest backend/tests/ -q -p no:cacheprovider`

**282 passed, 0 failed, in 396.29s (0:06:36).** Suite total is 282
(273 Phase 1–12 + 9 fix tests). T3.16 — the original failing test —
passes (also confirmed alone: 1 passed in 1.02s). No production code
outside the two fix files was changed; the only other edits are the
two test updates and the one report line above.

## 5. Live database verification

`data/ane.db` — checked by the coordinator before and after the
fix work and after both full-suite runs:

- sha256 `4e1cf884d01018127ce8b204fc3908578ca4be5c56805fb828b6dbc996b32e68`
  (unchanged across both full-suite runs; the T12.20 dry-run test
  also asserts the hash is identical before/after)
- `PRAGMA integrity_check`: ok; `foreign_key_check`: clean
- 55 sources / 8 articles / 8 jobs / 55 source checks / 2 logs —
  contents identical to the Phase 12 state (8 BBC Mode B articles,
  all `discovered`; 8 pending extract jobs; sources last checked
  2026-11-29 10:45:21). The fix agent wrote nothing to the live DB.
- Migrations 0001–0004 present.

Notes:
- The file hash differs from the post-migration value recorded in
  the Phase 12 summary (`e2666179…`) with no row-level change — a
  file-level/WAL write, not a content change. Row counts, statuses,
  and timestamps were verified identical.
- The `/tmp/ane.db.pre-migrate-0004.bak` backup is gone: this VM
  wipes `/tmp` between sessions (known behaviour). The live DB
  itself is intact, so nothing is lost.

## 6. Acceptance matrix update (Phase 12 §31)

Phase 12 closed at **16 PASS, 2 PARTIAL, 0 FAIL**. After this fix:

- **Article updates: PARTIAL → PASS.** F1 closes the headline-change
  gap; T12.19 now asserts the update path end to end.
- **Scheduling: still PARTIAL.** Actions runs remain unproven — no
  repo exists yet (repo creation is pending, owner/parent via
  device-browser task). Nothing in this fix touches scheduling.

**Current standing: 17 PASS, 1 PARTIAL, 0 FAIL.**

## 7. What is still open (unchanged by this fix)

- Repo creation (`lawmint2018-commits/autonomous-news-engine`) —
  pending; then push, then D3 (Cloudflare token secret), then
  Phase 13 deployment.
- The 20 `unverified_vm` sources (7×404, 6×403, 2× transport 403,
  1×401 Reuters, 2× disconnects, 1× timeout, 1× USA Today bot-wall)
  still need the Actions-runner re-check and the 7 wrong-URL feeds
  corrected — Phase 13 work, judged from runner results only.
- Mode C writer proven on fixtures only; no live Mode C article yet.
