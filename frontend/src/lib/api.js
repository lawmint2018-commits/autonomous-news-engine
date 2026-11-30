/*
 * The data layer. Components read it with React 19's `use()` inside <Suspense>.
 *
 * The newsroom JSON is generated from the live engine database on every
 * collect cycle (backend/app/sitegen/newsroom.py) — real published articles only.
 * No sample content, no invented read counts, no market figures.
 * `published` / `at` are absolute UTC timestamps (ISO 8601), never offsets
 * from page-load time, so the JSON stays correct until the next deploy.
 *
 * The fast path: the collect cycle also writes a live newsroom
 * (data/newsroom.json) to the repo, and this module fetches it from the
 * repo (raw.githubusercontent, 5-minute CDN cache) first, so a fresh
 * Mode B story reaches readers without waiting for the next batched
 * Pages deploy. When the repo fetch fails or times out, it falls back
 * to /data/newsroom.json served by the deployment itself.
 */

const RAW_NEWSROOM_URL =
  'https://raw.githubusercontent.com/lawmint2018-commits/autonomous-news-engine/main/data/newsroom.json';

async function fetchJson(url, timeoutMs = 5000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(url, { signal: controller.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  } finally {
    clearTimeout(timer);
  }
}

async function loadRaw() {
  try {
    return await fetchJson(RAW_NEWSROOM_URL);
  } catch {
    // Repo fetch failed (offline, CORS, timeout): fall back to the
    // deployment's own data file rather than failing the page.
  }
  const res = await fetch('/data/newsroom.json');
  if (!res.ok) {
    throw new Error(`Newsroom data unavailable (HTTP ${res.status}).`);
  }
  return res.json();
}

let newsroomPromise;

function hydrate(raw) {
  // No-source-mention rule: every story is by the USNews7 newsroom.
  // Older cached JSON may still carry per-publisher authors; fall
  // back to the newsroom author when the key is unknown.
  const fallbackAuthor = {
    name: 'USNews7 Newsroom',
    role: 'Newsroom',
    bio: 'Written by the USNews7 newsroom.',
  };
  const stories = raw.stories.map((s) => ({
    ...s,
    published: new Date(s.published),
    author: raw.authors[s.author] || fallbackAuthor,
  }));
  const byId = Object.fromEntries(stories.map((s) => [s.id, s]));
  const latest = [...stories].sort((a, b) => b.published - a.published);
  return {
    ...raw,
    stories,
    byId,
    latest,
    live: (raw.live || []).map((u) => ({ ...u, at: new Date(u.at) })),
  };
}

export function getNewsroom() {
  newsroomPromise ??= loadRaw().then(hydrate);
  return newsroomPromise;
}

export function retryNewsroom() {
  newsroomPromise = undefined;
}

// --- Live polling (Phase 19, real-time sync) -------------------------
//
// An open page re-fetches the live newsroom every 2 minutes and
// re-renders when the data changed, so a fresh story appears without
// a reload. The poll hits the same fast path as the initial load
// (raw.githubusercontent, 5-minute CDN cache), so it sees a new
// story at most ~5 minutes after the collect cycle committed it.
// Polling pauses while the tab is hidden and runs once immediately
// when the tab becomes visible again. The cached promise is swapped
// for an already-resolved one, so `use()` returns the fresh data
// without re-suspending (no skeleton flash).

const POLL_INTERVAL_MS = 120000;

const updateListeners = new Set();

export function onNewsroomUpdate(fn) {
  updateListeners.add(fn);
  return () => {
    updateListeners.delete(fn);
  };
}

function fingerprint(stories) {
  const top = (stories || []).slice(0, 3);
  const newest = stories && stories[0] ? stories[0].published : "";
  const newestMs =
    newest instanceof Date
      ? newest.getTime()
      : new Date(newest || 0).getTime();
  return [
    (stories || []).length,
    top.map((s) => s.id).join(","),
    newestMs,
  ].join("|");
}

let pollTimer = null;
let lastFingerprint = null;
let visibilityHandler = null;

async function checkForUpdates() {
  if (document.visibilityState !== "visible") return;
  let raw;
  try {
    raw = await loadRaw();
  } catch {
    return; // Offline / timeout: keep showing the current data.
  }
  const fp = fingerprint(raw.stories);
  if (lastFingerprint === null) {
    lastFingerprint = fp;
    return;
  }
  if (fp === lastFingerprint) return;
  lastFingerprint = fp;
  newsroomPromise = Promise.resolve(hydrate(raw));
  updateListeners.forEach((fn) => {
    try {
      fn();
    } catch {
      /* a listener must never break the poll loop */
    }
  });
}

export function startLivePolling(intervalMs = POLL_INTERVAL_MS) {
  if (pollTimer !== null) return stopLivePolling;
  // Seed the fingerprint from what the page already shows, so the
  // first poll only fires when something actually changed.
  getNewsroom()
    .then((data) => {
      if (lastFingerprint === null) {
        lastFingerprint = fingerprint(data.stories);
      }
    })
    .catch(() => {
      /* initial load failed; the first poll seeds instead */
    });
  pollTimer = setInterval(checkForUpdates, intervalMs);
  visibilityHandler = () => {
    if (document.visibilityState === "visible") checkForUpdates();
  };
  document.addEventListener("visibilitychange", visibilityHandler);
  return stopLivePolling;
}

export function stopLivePolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  if (visibilityHandler !== null) {
    document.removeEventListener("visibilitychange", visibilityHandler);
    visibilityHandler = null;
  }
}

// Simulates a network write so optimistic UI has something to wait for.
export function persistSaved(ids) {
  return new Promise((resolve) => {
    setTimeout(() => {
      try {
        localStorage.setItem('usnews7:saved', JSON.stringify(ids));
      } catch {
        /* storage unavailable: keep in memory */
      }
      resolve(ids);
    }, 280);
  });
}

export function loadSaved() {
  try {
    const v = JSON.parse(localStorage.getItem('usnews7:saved') || '[]');
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}
