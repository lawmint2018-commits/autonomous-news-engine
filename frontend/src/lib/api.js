/*
 * The data layer. Components read it with React 19's `use()` inside <Suspense>.
 *
 * The newsroom JSON is generated from the live engine database on every
 * deploy (backend/app/sitegen/newsroom.py) — real published articles only.
 * No sample content, no invented read counts, no market figures.
 * `published` / `at` are absolute UTC timestamps (ISO 8601), never offsets
 * from page-load time, so the JSON stays correct until the next deploy.
 */

let newsroomPromise;

async function loadRaw() {
  const res = await fetch('/data/newsroom.json');
  if (!res.ok) {
    throw new Error(`Newsroom data unavailable (HTTP ${res.status}).`);
  }
  return res.json();
}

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

// Newsletter signups are not open yet: there is no mailing backend.
// The form reports this honestly instead of pretending to subscribe.
export async function subscribe() {
  throw new Error('Newsletter signups aren’t open yet — check back soon.');
}
