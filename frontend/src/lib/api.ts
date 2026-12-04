/*
 * The data layer. Ported from the previous frontend
 * (frontend/src/lib/api.js at 20bd9dc) to TypeScript for the redesign.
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

import type { Author } from '../data/types'

export interface RawStory {
  id: string
  section: string
  topics?: string[]
  major?: boolean
  title: string
  dek: string
  author: string
  mode?: string
  published: string
  readMins: number
  summary?: string[]
  body: (string | { type: 'h'; text: string } | { type: 'quote'; text: string; by?: string })[]
  image: string | null
  imageThumb?: string | null
  imageWidth?: number
  thumbWidth?: number
  imageHeight?: number
  imageAlt: string
  imageCredit?: string | null
  live?: boolean
}

export interface RawLiveItem {
  text: string
  at: string
  story: string
  key?: boolean
}

export interface RawNewsroom {
  authors: Record<string, Author>
  stories: RawStory[]
  live?: RawLiveItem[]
  liveQueued?: string[]
  ticker?: { text: string; story: string }[]
}

/** A raw story with its timestamp parsed and its author resolved. */
export interface HydratedStory extends Omit<RawStory, 'published' | 'author'> {
  published: Date
  /** The author key as it arrived in the JSON (before the fallback). */
  authorKey: string
  author: Author
}

export interface HydratedLiveItem extends Omit<RawLiveItem, 'at'> {
  at: Date
}

export interface HydratedNewsroom extends Omit<RawNewsroom, 'stories' | 'live'> {
  stories: HydratedStory[]
  byId: Record<string, HydratedStory>
  latest: HydratedStory[]
  live: HydratedLiveItem[]
  liveQueued: string[]
  ticker: { text: string; story: string }[]
}

const RAW_NEWSROOM_URL =
  'https://raw.githubusercontent.com/lawmint2018-commits/autonomous-news-engine/main/data/newsroom.json'

// Same host, for thumbnails: the newsroom carries thumbnails as
// deploy-relative /images/*-thumb.jpg, but the live Pages deploy
// does not serve them (Visuals audit 2026-12-01: all 81 Mode R thumbs
// 404 on usnews7.com, while the files exist in the repo and return
// 200 from the raw host). Serve them from the raw host, exactly like
// the full-size images already are. Revert to the relative path once
// a deploy is verified to serve /images/*-thumb.jpg.
const RAW_IMAGE_BASE =
  'https://raw.githubusercontent.com/lawmint2018-commits/autonomous-news-engine/main/storage/images/'

async function fetchJson(url: string, timeoutMs = 5000): Promise<RawNewsroom> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const res = await fetch(url, { signal: controller.signal })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    return (await res.json()) as RawNewsroom
  } finally {
    clearTimeout(timer)
  }
}

async function loadRaw(): Promise<RawNewsroom> {
  try {
    return await fetchJson(RAW_NEWSROOM_URL)
  } catch {
    // Repo fetch failed (offline, CORS, timeout): fall back to the
    // deployment's own data file rather than failing the page.
  }
  const res = await fetch('/data/newsroom.json')
  if (!res.ok) {
    throw new Error(`Newsroom data unavailable (HTTP ${res.status}).`)
  }
  return (await res.json()) as RawNewsroom
}

let newsroomPromise: Promise<HydratedNewsroom> | undefined

// Rewrite-provider leak: a provider reply once opened with "The
// requested body is below; I'll preserve the facts and avoid the
// headline." — strip that exact prefix from the dek and body strings
// at display time. The prompt must be fixed upstream so new leaks
// don't appear in other wordings.
const LEAK_PREFIX = "The requested body is below; I'll preserve the facts and avoid the headline."
export const stripLeak = (t: string): string =>
  typeof t === 'string' && t.startsWith(LEAK_PREFIX) ? t.slice(LEAK_PREFIX.length).trimStart() : t

export const FALLBACK_AUTHOR: Author = {
  name: 'USNews7 Newsroom',
  role: 'Newsroom',
  bio: 'Written by the USNews7 newsroom.',
}

export function hydrate(raw: RawNewsroom): HydratedNewsroom {
  // No-source-mention rule: every story is by the USNews7 newsroom.
  // Older cached JSON may still carry per-publisher authors; fall
  // back to the newsroom author when the key is unknown.
  const stories: HydratedStory[] = raw.stories.map((s) => ({
    ...s,
    published: new Date(s.published),
    authorKey: s.author,
    author: raw.authors[s.author] || FALLBACK_AUTHOR,
    dek: stripLeak(s.dek),
    body: Array.isArray(s.body)
      ? s.body.map((b) =>
          typeof b === 'string'
            ? stripLeak(b)
            : b && typeof b.text === 'string'
              ? { ...b, text: stripLeak(b.text) }
              : b,
        )
      : s.body,
    // Thumbnails arrive as /images/*-thumb.jpg (deploy-relative);
    // re-host them to the raw host — see RAW_IMAGE_BASE above.
    imageThumb:
      typeof s.imageThumb === 'string' && s.imageThumb.startsWith('/images/')
        ? RAW_IMAGE_BASE + s.imageThumb.slice('/images/'.length)
        : s.imageThumb,
  }))
  const byId = Object.fromEntries(stories.map((s) => [s.id, s]))
  const latest = [...stories].sort((a, b) => b.published.getTime() - a.published.getTime())
  return {
    ...raw,
    stories,
    byId,
    latest,
    live: (raw.live || []).map((u) => ({ ...u, at: new Date(u.at) })),
    liveQueued: raw.liveQueued || [],
    ticker: raw.ticker || [],
  }
}

export function getNewsroom(): Promise<HydratedNewsroom> {
  newsroomPromise ??= loadRaw().then(hydrate)
  return newsroomPromise
}

export function retryNewsroom(): void {
  newsroomPromise = undefined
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
// for an already-resolved one, so readers get the fresh data
// without a loading flash.

const POLL_INTERVAL_MS = 120000

const updateListeners = new Set<() => void>()

export function onNewsroomUpdate(fn: () => void): () => void {
  updateListeners.add(fn)
  return () => {
    updateListeners.delete(fn)
  }
}

function fingerprint(stories: RawStory[] | HydratedStory[] | undefined): string {
  const top = (stories || []).slice(0, 3)
  const newest = stories && stories[0] ? stories[0].published : ''
  const newestMs =
    newest instanceof Date
      ? newest.getTime()
      : new Date(newest || 0).getTime()
  return [
    (stories || []).length,
    top.map((s) => s.id).join(','),
    newestMs,
  ].join('|')
}

let pollTimer: ReturnType<typeof setInterval> | null = null
let lastFingerprint: string | null = null
let visibilityHandler: (() => void) | null = null

async function checkForUpdates(): Promise<void> {
  if (document.visibilityState !== 'visible') return
  let raw: RawNewsroom
  try {
    raw = await loadRaw()
  } catch {
    return // Offline / timeout: keep showing the current data.
  }
  const fp = fingerprint(raw.stories)
  if (lastFingerprint === null) {
    lastFingerprint = fp
    return
  }
  if (fp === lastFingerprint) return
  lastFingerprint = fp
  newsroomPromise = Promise.resolve(hydrate(raw))
  updateListeners.forEach((fn) => {
    try {
      fn()
    } catch {
      /* a listener must never break the poll loop */
    }
  })
}

export function startLivePolling(intervalMs: number = POLL_INTERVAL_MS): () => void {
  if (pollTimer !== null) return stopLivePolling
  // Seed the fingerprint from what the page already shows, so the
  // first poll only fires when something actually changed.
  getNewsroom()
    .then((data) => {
      if (lastFingerprint === null) {
        lastFingerprint = fingerprint(data.stories)
      }
    })
    .catch(() => {
      /* initial load failed; the first poll seeds instead */
    })
  pollTimer = setInterval(checkForUpdates, intervalMs)
  visibilityHandler = () => {
    if (document.visibilityState === 'visible') checkForUpdates()
  }
  document.addEventListener('visibilitychange', visibilityHandler)
  return stopLivePolling
}

export function stopLivePolling(): void {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (visibilityHandler !== null) {
    document.removeEventListener('visibilitychange', visibilityHandler)
    visibilityHandler = null
  }
}

// Simulates a network write so optimistic UI has something to wait for.
export function persistSaved(ids: string[]): Promise<string[]> {
  return new Promise((resolve) => {
    setTimeout(() => {
      try {
        localStorage.setItem('usnews7:saved', JSON.stringify(ids))
      } catch {
        /* storage unavailable: keep in memory */
      }
      resolve(ids)
    }, 280)
  })
}

export function loadSaved(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem('usnews7:saved') || '[]')
    return Array.isArray(v) ? v : []
  } catch {
    return []
  }
}
