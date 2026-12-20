/*
 * The adapter: real newsroom.json → the new frontend's Story / Newsroom types.
 *
 * The real data (generated from the live DB by backend/app/sitegen/newsroom.py)
 * carries absolute ISO timestamps, real authors, a `major` flag, war-topic
 * ids and real photo URLs. The demo carried relative `minsAgo` numbers,
 * 16 fictional authors, invented read counts and market figures, and bare
 * photo slugs under public/photos/. Every gap in the plan (§6) is closed here:
 *
 * - published (ISO) → minsAgo + ts (epoch ms, for the relative-time formatter)
 * - author key → its real author ("USNews7 Newsroom" for news,
 *   "Nadeem" for opinion); unknown keys fall back to the newsroom
 * - topics / major / imageCredit added to the Story type
 * - reads / markets dropped entirely (no honest replacement exists)
 * - image: the real URL is used directly, imageThumb as the small variant
 * - SEVEN = first 7 MAJOR, non-opinion stories, newest first; FEATURE = the
 *   next major story; TOP = the next 6; Latest = fresh major only — all with
 *   the previous homepage's no-duplicate / near-duplicate rules, so no story
 *   appears twice on the home page.
 */

import { FALLBACK_AUTHOR, type HydratedNewsroom } from '../lib/api'
import type { LStory, Newsroom } from './types'

export const REAL_AUTHOR_KEY = 'usnews7-newsroom'
/** Opinion pieces are bylined to Nadeem personally, not the newsroom. */
export const OPINION_AUTHOR_KEY = 'nadeem'

export interface AdaptedNewsroom extends Newsroom {
  /** First 7 major, non-opinion stories, newest first ("Today's 7"). */
  seven: string[]
  /** The next major story not already in SEVEN (the feature band). */
  feature: string | null
  /** The next 6 major stories after SEVEN + FEATURE (Top stories). */
  top: string[]
  /** Opinion stories, newest first (shown only when any exist). */
  opinion: string[]
  /** Fresh major stories not already on the home page (the Latest wire). */
  latest: string[]
  /** The story the "Live" button links to (first key live update's story). */
  liveStory: string | null
  /** Ticker story ids that exist in the data (search fallback only). */
  tickerIds: string[]
}

// Two different sources filing the same event produce near-identical
// headlines on the homepage. The backend dedup is the real fix; on the
// homepage we keep only the first of a near-duplicate pair so one
// event never appears twice on the page. A pair counts as the same
// event when the first five words of the normalised title match,
// after stripping a short leading "Source:" label.
export function dupKey(title: string): string {
  let t = title.toLowerCase().replace(/['’]/g, '')
  const colon = t.indexOf(':')
  if (colon > 0 && colon <= 24) {
    const head = t.slice(0, colon).trim()
    if (head.split(' ').filter(Boolean).length <= 4) t = t.slice(colon + 1)
  }
  return t
    .replace(/[^a-z0-9 ]+/g, ' ')
    .split(' ')
    .filter(Boolean)
    .slice(0, 5)
    .join(' ')
}

export function adaptNewsroom(data: HydratedNewsroom, now: number = Date.now()): AdaptedNewsroom {
  // Carry every author the backend emitted (newsroom + Nadeem when
  // opinion is present). Dropping all but the newsroom here made
  // opinion cards render "USNews7 Newsroom" even though the story's
  // author key was 'nadeem'. Any unknown author key in stale cached
  // JSON still falls back to the newsroom author below
  // (no-source-mention rule).
  const authors = {
    ...data.authors,
    [REAL_AUTHOR_KEY]: data.authors?.[REAL_AUTHOR_KEY] || FALLBACK_AUTHOR,
  }

  const stories: LStory[] = data.stories.map((s) => ({
    id: s.id,
    section: s.section,
    topics: s.topics ?? [],
    major: s.major !== false,
    title: s.title,
    dek: s.dek,
    author: data.authors[s.authorKey] ? s.authorKey : REAL_AUTHOR_KEY,
    image: s.image ?? null,
    imageThumb: s.imageThumb ?? null,
    imageWidth: s.imageWidth,
    thumbWidth: s.thumbWidth,
    imageHeight: s.imageHeight,
    imageAlt: s.imageAlt,
    imageCredit: s.imageCredit ?? undefined,
    minsAgo: Math.max(0, Math.round((now - s.published.getTime()) / 60000)),
    readMins: s.readMins,
    body: s.body,
    summary: s.summary,
    live: s.live ?? false,
    ts: s.published.getTime(),
  }))

  const byId = Object.fromEntries(stories.map((s) => [s.id, s]))
  const latest = [...stories].sort((a, b) => b.ts - a.ts)
  const major = latest.filter((s) => s.major && s.section !== 'opinion')

  // Shared exclusion set: a story (or its near-duplicate) is used once.
  const used = new Set<string>()
  const usedKeys = new Set<string>()
  const take = (list: LStory[], n: number): LStory[] => {
    const out: LStory[] = []
    for (const s of list) {
      if (out.length >= n) break
      if (used.has(s.id)) continue
      const k = dupKey(s.title)
      if (usedKeys.has(k)) continue
      used.add(s.id)
      usedKeys.add(k)
      out.push(s)
    }
    return out
  }

  const seven = take(major, 7)
  const feature = take(major, 1)[0] ?? null
  const top = take(major, 6)
  // Opinion draws from the full flow (it is not a news section and
  // never carries the major flag) but still joins the shared
  // exclusion set, so its headlines cannot repeat in the Latest wire.
  // Only Nadeem's own pieces count as opinion here: sports/news items
  // that landed in the opinion section are not his columns and must
  // not surface under the Opinion heading.
  const opinion = take(
    latest.filter((s) => s.section === 'opinion' && s.author === OPINION_AUTHOR_KEY),
    3,
  )
  // The wire uses take(), not a plain filter, so two sources filing
  // the same event cannot both appear in it either.
  const latestWire = take(major, major.length)

  const live = data.live.map((u) => ({
    minsAgo: Math.max(0, Math.round((now - u.at.getTime()) / 60000)),
    text: u.text,
    key: u.key,
    story: u.story,
  }))
  const keyLive = live.find((u) => u.key && u.story && byId[u.story])
  const firstLive = live.find((u) => u.story && byId[u.story])
  const liveStory = keyLive?.story ?? firstLive?.story ?? seven[0]?.id ?? latest[0]?.id ?? null
  const ticker = data.ticker.map((t) => ({ text: t.text, story: t.story }))
  const tickerIds = ticker.map((t) => t.story).filter((id) => byId[id])

  return {
    stories,
    authors,
    live,
    liveQueued: data.liveQueued,
    ticker,
    seven: seven.map((s) => s.id),
    feature: feature?.id ?? null,
    top: top.map((s) => s.id),
    opinion: opinion.map((s) => s.id),
    latest: latestWire.map((s) => s.id),
    liveStory,
    tickerIds,
  }
}
