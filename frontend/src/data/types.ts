export type Block =
  | string
  | { type: 'h'; text: string }
  | { type: 'quote'; text: string; by?: string }

export interface Story {
  id: string
  section: string
  title: string
  dek: string
  author: string
  image: string
  imageAlt: string
  minsAgo: number
  readMins: number
  reads: number
  body: Block[]
  summary?: string[]
  live?: boolean
  format?: 'explainer'
}

export interface Author {
  name: string
  role: string
  bio: string
}

export interface Market {
  id: string
  name: string
  value: number
  change: number
  unit?: '$' | '%'
}

export interface Newsroom {
  stories: Story[]
  authors: Record<string, Author>
  live: { minsAgo: number; text: string; key?: boolean }[]
  liveQueued: string[]
  markets: Market[]
  ticker: { text: string; story: string }[]
}

/** A translation pack: interface strings plus every piece of story content. */
export interface Pack {
  ui: Record<string, string>
  sections: Record<string, { name: string; desc: string }>
  stories: Record<string, { t: string; d: string; a: string; s?: string[]; b: (string | [string, string])[] }>
  authors: Record<string, { r: string; b: string }>
  live: string[]
  queued: string[]
  markets: Record<string, string>
}

/** A live update with the index of its text in the base or queued list. */
export interface LiveItem {
  ts: number
  key: boolean
  src: 'live' | 'queued'
  i: number
  fresh?: boolean
}
