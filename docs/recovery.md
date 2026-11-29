# Recovery — when something goes wrong

Rules for every scenario below: **do not delete anything until you
have a copy**, **do not "fix" a failure by re-running the same thing
louder**, and **check the live surface before declaring anything
fixed** (open `https://usnews7.com` in a fresh session and look at
the newest article's date).

Where the backups live:

- **Primary:** the versioned database in git history — every
  collection run commits `data/ane.db`. Any past state:
  `git log --oneline -- data/ane.db`, then check out that version.
- **Second layer:** weekly snapshot artifacts from `backup.yml`
  (**Actions → Backup → run → Artifacts → `ane-backup-<run number>`**,
  90-day retention). Local snapshots, if any were made, live in
  `data/backups/` as `ane-<YYYYMMDD-HHMMSS>.db` with a manifest in
  `data/backups/backups.json`.
- **Deploy state:** `data/last_deploy.json` (last deployment's `url`,
  `id`, `project`, `deployed_at`) and `data/last_deploy_hash.txt`
  (SHA-256 of the last deployed `dist/`), both committed to the repo.
- **Cycle state:** `data/last_cycle.json` (last cycle summary) and
  `data/health.json` (scheduler/publishing health), both committed by
  collection runs.

## 1. A collect run fails

First, decide which kind of failure it is — they have different fixes.

### The run is red (exit 1 or a failed step)

Open the run's log. `run_cycle` exits 1 only when the cycle could not
start at all: migrations failed, settings invalid, or the database
could not be opened. Everything else is a *step* failure: the run
stays green, the failure is recorded in the printed JSON summary
(`steps[<name>].status == "failed"`, `errors.<name>`) and in
`system_logs` (component `run_cycle`, level `ERROR`).

| Symptom | Likely cause | Action |
|---|---|---|
| `migrate` step / exit 1, migration error | A migration file is bad or the DB is locked/corrupt | Do not re-run blindly. Check `python -m backend.app.migrate status --db data/ane.db` locally on a copy (see §2). A failed migration rolls back — no version is recorded — so the DB is unchanged; find the bad SQL first |
| `monitor` step failed | Feed fetcher error affecting all feeds (network on the runner, or a settings error) | Read `errors.monitor`. If it is one bad feed, the monitor records that source as failed and continues — that is normal, not this scenario. If *all* feeds fail, check the runner's network from the log, then dispatch `manual.yml → fetch_now` once |
| `jobs` step failed | Worker crash (extraction error on a poison article) | The failed job lands in the review queue (non-retryable) or stays retryable. Dispatch `manual.yml → retry_failed_jobs` with a small limit (e.g. 5) and watch the log |
| `publish` step failed | Publishing gate error | Read `errors.publish`. Articles stay `extracted`; nothing is lost. Fix the cause, then dispatch `manual.yml → requeue_review` |
| `sitegen` step failed | Sitegen crash on a bad article (bad slug, bad image path) | The previous `dist/` is untouched in the repo (sitegen writes fresh output; the deploy workflow regenerates anyway). Find the offending article in the log, unpublish it if needed (`manual.yml → unpublish_article`), then `rebuild_site` |
| Run timed out (15 min) | A hung feed fetch or a run over budget | Nothing to repair: the next scheduled run recovers stuck jobs via lease recovery (Phase 7) and resumes from each source's `last_checked_at`. If timeouts repeat, lower `--max-feeds` on a manual dispatch and investigate the slow feed in the log |

### The run is green but nothing is collected

Check `data/last_cycle.json` from the latest run:

- `sources_checked: 0` — the monitor found no due sources. Every
  source's `last_checked_at` may be in the future (clock skew) or all
  sources may be disabled. Check the source table; do not force it —
  dispatch `manual.yml → fetch_now` once with a limit and read the
  result.
- `discovered: 0` for many runs — a supply drought, not a breakage
  (see `docs/maintenance.md`, "Is the site fresh?"). Check
  `sources_failed`: if many feeds fail at once from the runner, that
  is a runner-network event; wait for the next runs before acting.
- `published: 0` while `discovered > 0` — articles are stuck in
  `extracted` or in review. Dispatch `manual.yml → requeue_review`
  with a small limit and read its output (`published` / `refused` /
  `failed` counts; refusals are recorded per article, not crashes).

### Re-running a single cycle by hand

```bash
# Dry run first — fetch/parse only, writes nothing:
python -m backend.app.run_cycle --db data/ane.db --dry-run --max-feeds 5
# Then for real (in Actions: dispatch collect.yml, or manual.yml → fetch_now):
python -m backend.app.run_cycle --db data/ane.db --max-feeds 20
```

In Actions, prefer dispatching the workflow over pushing an empty
commit — the workflows are the production path, and their logs are
where the evidence lives.

## 2. The DB commit-back conflicts

`collect.yml`, `deploy.yml`, and `manual.yml` all commit back with the
same pattern:

```bash
git pull --rebase
git push || (git pull --rebase && git push)
```

A conflict means another run landed a commit first (a slow run
overlapping the next schedule, or a manual run landing mid-cycle).
The workflows already retry once. If the step still fails:

1. **Nothing is lost.** The run's DB changes exist in the runner log
   only as a summary — but collection is idempotent (dedup by
   `(source_id, canonical_url)` + fingerprint), so the next run
   re-derives the same articles from the feeds. Do not try to rescue
   the runner's filesystem; it is gone when the job ends.
2. Check that the concurrency groups are intact: `collect.yml` and
   `manual.yml` share `ane-collect`, `deploy.yml` uses `ane-deploy`,
   all with `cancel-in-progress: false`. If someone edited a workflow
   to a different group, two writers can land on the same SQLite file
   — restore the groups before anything else.
3. If conflicts repeat every run, the runs are overlapping because a
   run takes longer than 15 minutes: check the run durations in the
   Actions history. The fix is to make runs faster (lower
   `--max-feeds` / `--max-jobs`), not to force-push.
4. **Never force-push** (`git push --force`) to this repo. The
   versioned database is the primary backup; a force-push can destroy
   the only copy of a 15-minute DB state. If a rebase ever reports a
   real content conflict in `data/ane.db` (binary file — git cannot
   merge it), resolve it by keeping one side whole: take the newer
   run's DB, or take `main`'s DB and let the next cycle re-derive
   from the feeds. Never hand-edit the binary file.

### "Database is locked" / corrupt DB

- `database is locked` means two writers ran at once (see above) or a
  previous process died holding the lock. SQLite's busy timeout is
  30 s (`ANE_SQLITE_BUSY_TIMEOUT_MS`); a transient lock clears on
  retry. A persistent lock means a second writer exists — find it.
- **Suspected corruption:** verify before touching anything:
  ```bash
  cp data/ane.db /tmp/ane-check.db
  python -m backend.app.services.backup_manager verify --backup /tmp/ane-check.db
  sqlite3 /tmp/ane-check.db "PRAGMA integrity_check;"
  ```
  Always work on a **copy** — never run repair commands on the live
  file. If the copy fails integrity, restore from the newest good
  state: first `git log --oneline -- data/ane.db` for the last good
  commit, or a snapshot artifact (see §6). If the live `data/ane.db`
  itself is corrupt in the repo, replace it with the restored file in
  a normal commit — do not rewrite history.

## 3. A deploy fails, or the site shows stale content

### Deploy workflow is red

Read the failing step in the Deploy run's log:

| Error | Meaning | Action |
|---|---|---|
| `CLOUDFLARE_API_TOKEN is not set` / `CF_ACCOUNT_ID is not set` | A repo setting is missing | Set it per `docs/deployment.md` §2, then re-dispatch Deploy. Nothing was deployed; the site is untouched |
| `EMPTY_DEPLOY_REFUSED` | `dist/` has no files or no `/index.html` | Do **not** force it — an empty manifest once 404'd the whole old site. Regenerate locally / via `manual.yml → rebuild_site`, confirm `dist/index.html` exists, then re-dispatch Deploy |
| `UPLOAD_FAILED` / `UPSERT_FAILED` / `DEPLOYMENT_FAILED` with a Cloudflare error body | Cloudflare rejected the deploy (bad token scope, account issue, or a transient API error) | If the token scope is wrong, fix the token (see "Rotating the token" in `docs/maintenance.md`) and re-dispatch. If transient, re-dispatch once and watch. The previous deployment keeps serving throughout |
| `could not create Pages project` | Project creation failed (permissions, or a name clash) | Check the token has Pages:Edit and the account ID is right. If a project named `usnews7` exists under a different account, that is the clash — see §4 |
| Hash step / commit-back fails | Same as §2 (rebase/push conflict on `data/last_deploy_hash.txt`) | Retry the workflow once; the next scheduled deploy re-computes the hash anyway |

### Deploy is green but the site is stale

Work down this list, in order — do not skip to re-deploying:

1. **Did anything publish?** `data/last_cycle.json` → `published`.
   If nothing published, there is nothing to deploy; the deploy
   workflow correctly said `no changes, skipping deploy`.
2. **Did the deploy actually run?** **Actions → Deploy** → last run:
   `changed=true` + a `LIVE_URL` line, or `changed=false` (nothing
   new — correct behaviour)? Check `data/last_deploy.json` for the
   last deployment's `deployed_at` and `id`.
3. **Is it a cache?** Open `https://usnews7.com` in a fresh browser
   session / private window and check the newest article's date.
   Cloudflare Pages serves the new deployment once it is live; a
   stale-looking page in one browser is usually that browser's cache.
4. **Force a clean rebuild + deploy:**
   ```bash
   # Manual workflow: operation=rebuild_site, then dispatch Deploy.
   # Locally:
   python -m backend.app.sitegen.build --db data/ane.db --out dist
   ls dist/index.html   # must exist
   ```
   Then dispatch **Actions → Deploy → Run workflow**. If it still says
   `no changes, skipping deploy` while the site is stale, the hash
   file disagrees with reality: compare `data/last_deploy_hash.txt`
   with a fresh hash of `dist/` — if they match but the live site is
   old, the live site is not serving the deployment in
   `data/last_deploy.json` (see §4, domain/project mismatch).
5. **Check the deployment itself:** open the `url` from
   `data/last_deploy.json` (the `*.pages.dev` deployment URL) directly.
   If the deployment URL is fresh but `usnews7.com` is stale, the
   custom domain is pointing at the wrong project/deployment — see §4.

## 4. The Pages project is deleted

The deploy script recreates the project when it does not exist
(GET fails → POST with `production_branch: main`), so the next
scheduled Deploy (or a manual dispatch) restores the project and
publishes the current `dist/` on its own. What it does **not**
restore automatically:

- **The custom domain.** A fresh project has no custom domain
  attached. Re-attach `usnews7.com` in the Cloudflare dashboard
  (**Workers & Pages → usnews7 → Custom domains**), exactly as in
  `docs/deployment.md` §5, and verify it shows **Active** and serves
  the new site in a fresh session.
- **Deployment history.** Old deployment IDs in `data/last_deploy.json`
  are gone; the next deploy writes a new record. Do not try to
  restore old deployment IDs — they are informational, and the new
  deploy replaces them.
- If the project was deleted because the **account** changed, update
  the `CF_ACCOUNT_ID` repo Variable to the new account first, then
  dispatch Deploy.

After recovery, confirm: `https://usnews7.pages.dev` serves the site,
`https://usnews7.com` serves the site, and the newest article's date
is current.

## 5. The repo is lost

"Lost" has two very different severities — check which one you are in:

### A local clone still exists (or any clone exists anywhere)

The repo is not lost; it is un-pushed or un-cloned. The clone holds
the full history, including every committed `data/ane.db` state:

```bash
# If the GitHub repo was deleted, recreate it as public under
# lawmint2018-commits with the same name, then:
git remote set-url origin https://github.com/lawmint2018-commits/autonomous-news-engine.git
git push -u origin main
# Re-create the two repo settings (docs/deployment.md §2) and
# re-enable Actions. Workflows run on push/schedule once the repo
# exists; dispatch Deploy once by hand to confirm.
```

### No clone exists anywhere

Then the code and the versioned DB history are gone with the repo.
Recover in this order:

1. **Code:** there is no other copy in this project — the repo is the
   only home of the code. Rebuilding means re-creating the tree from
   whatever local copies exist (a developer machine, a downloaded
   artifact). Be honest about that; do not claim a copy exists that
   does not.
2. **Database:** the newest state is the latest weekly snapshot
   artifact (**Actions** is gone with the repo, so this only helps if
   someone downloaded an artifact earlier — artifacts live 90 days
   and are reachable only while the repo exists; download the current
   one now, before you ever need it, and keep it somewhere safe).
   Otherwise the newest `data/ane.db` is whatever copy exists locally.
   Restore it with:
   ```bash
   python -m backend.app.services.backup_manager restore --backup <snapshot>.db --db data/ane.db
   ```
   then `python -m backend.app.migrate status --db data/ane.db` to
   confirm the schema version, and re-seed only if the source registry
   is missing (`python -m backend.app.seed_sources --db data/ane.db --no-verify`).
3. **Cloudflare side:** the Pages project and the live site survive a
   repo loss (they live in Cloudflare, not GitHub). Do not delete the
   project. Once the repo is rebuilt, set the two repo settings and
   dispatch Deploy — the script finds the existing project and
   deploys to it.

**Prevention (do this now, not after a loss):** keep at least one
clone outside GitHub (a local machine), and download the latest
`ane-backup-*` artifact periodically — the 90-day artifact retention
is the only off-repo copy of the database that exists.

## 6. The Cloudflare token is revoked

Symptoms: every Deploy run fails at the deploy step with an
authentication error from the Cloudflare API, while Collect, Tests,
and Backup stay green. Collection keeps running and committing —
only deploys stop, so the site goes stale but stays up.

1. Create a **new** token in the Cloudflare dashboard with the
   **Pages:Edit** scope.
2. Update the repo Secret `CLOUDFLARE_API_TOKEN`
   (**Settings → Secrets and variables → Actions → Secrets**).
3. Dispatch **Actions → Deploy → Run workflow** and confirm it goes
   green and prints a `LIVE_URL`. That is the only proof the new
   token works.
4. If the old token was revoked because it was exposed, check the
   Deploy history for any deployment you did not trigger, and rotate
   immediately — do not wait for the next scheduled deploy.

While the token is down, nothing else needs to change: do not touch
the repo, the database, or the Pages project. The backlog of
collected articles deploys on the next successful run.

## 7. Restoring the database from a backup

Two sources, in order of preference:

### From git history (primary — normally the right choice)

```bash
git log --oneline -- data/ane.db            # find the last good commit
git show <commit>:data/ane.db > /tmp/ane-restore.db
python -m backend.app.services.backup_manager verify --backup /tmp/ane-restore.db
cp /tmp/ane-restore.db data/ane.db          # only after the verify passes
python -m backend.app.migrate status --db data/ane.db
```

### From a snapshot artifact (second layer)

1. Download the artifact (**Actions → Backup → run → Artifacts →
   `ane-backup-<run number>`**), unzip it, and note the `.db` file.
2. Verify it before restoring:
   ```bash
   python -m backend.app.services.backup_manager verify --backup <snapshot>.db
   ```
3. Restore:
   ```bash
   python -m backend.app.services.backup_manager restore --backup <snapshot>.db --db data/ane.db
   ```
   `restore` refuses when the target database is newer than the
   backup in a way it cannot reconcile — read its error rather than
   forcing it. If you must replace the live DB by hand, stop all
   workflows first (a collect run mid-restore writes to the file you
   are replacing), copy the verified snapshot over `data/ane.db`, run
   `migrate status`, and commit the result so the next cycle starts
   from the restored state.
4. After any restore, dispatch `manual.yml → fetch_now` once and
   confirm the cycle runs and `data/last_cycle.json` looks healthy
   before leaving it to the schedule. Articles collected between the
   backup and the restore are re-derived from the feeds by later
   cycles (idempotent dedup) — they are not permanently lost unless
   the feeds themselves have moved on.
