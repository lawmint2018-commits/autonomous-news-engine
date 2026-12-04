export type Block =
  | string
  | { type: 'h'; text: string }
  | { type: 'quote'; text: string; by?: string }

export interface Story {
  id: string
  section: string
  /** War/conflict topic ids from the classifier; may be []. */
  topics: string[]
  /** Engine-decided major flag; a story from an older JSON without the flag counts as major. */
  major: boolean
  title: string
  dek: string
  /** Author key into `authors` — always 'usnews7-newsroom' in real data. */
  author: string
  /** Full image URL, or null when the story has no photo (renders no <img> at all). */
  image: string | null
  imageThumb?: string | null
  imageWidth?: number
  thumbWidth?: number
  imageHeight?: number
  imageAlt: string
  /** Full licence-dump credit, or absent when the photo has none. */
  imageCredit?: string
  /** Minutes since publication, computed at load from the absolute `published` timestamp. */
  minsAgo: number
  readMins: number
  body: Block[]
  summary?: string[]
  /** Per-story live flag; always false in real data — liveness comes from the top-level `live` array. */
  live?: boolean
}

/** A story with its absolute publish time (epoch ms) for relative-time formatting. */
export type LStory = Story & { ts: number }

export interface Author {
  name: string
  role: string
  bio: string
}

export interface Newsroom {
  stories: LStory[]
  authors: Record<string, Author>
  /** Top major updates: `minsAgo` from the absolute `at` timestamp; `story` is the update's story id. */
  live: { minsAgo: number; text: string; key?: boolean; story?: string }[]
  liveQueued: string[]
  ticker: { text: string; story: string }[]
}

/** A live update with the index of its text in the base or queued list. */
export interface LiveItem {
  ts: number
  key: boolean
  src: 'live' | 'queued'
  i: number
  fresh?: boolean
  /** The story this update belongs to (base-list updates only); absent on queued items. */
  story?: string
}
