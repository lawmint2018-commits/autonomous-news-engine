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
  const stories = raw.stories.map((s) => ({
    ...s,
    published: new Date(s.published),
    author: raw.authors[s.author],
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
