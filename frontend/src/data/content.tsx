import { createContext, use, useEffect, useMemo, useState, useTransition, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import base from './newsroom.json'
import type { Author, LiveItem, Newsroom, Pack, Story } from './types'
import i18n, { loadPack } from '../i18n'
import { langOf, type Lang } from '../i18n/langs'
import { usePrefs, useToast } from '../state/store'

const NR = base as unknown as Newsroom
const LOAD = Date.now()

export type LStory = Story & { ts: number }

export const SECTION_IDS = ['us', 'world', 'business', 'tech', 'science', 'culture', 'opinion', 'explainers'] as const
const EN_SECTIONS: Record<string, { name: string; desc: string }> = {
  us: { name: 'U.S.', desc: 'Cities, water, energy and the systems Americans live inside.' },
  world: { name: 'World', desc: 'Borders, regions and the places rebuilding themselves.' },
  business: { name: 'Business', desc: 'Markets, money and the companies that set the price of things.' },
  tech: { name: 'Tech', desc: 'Chips, software and the question of who gets to use them.' },
  science: { name: 'Science', desc: 'Oceans, space and the brain, reported from the instruments.' },
  culture: { name: 'Culture', desc: 'Books, museums and the ideas people are arguing about.' },
  opinion: { name: 'Opinion', desc: 'Arguments and analysis from our columnists and contributors.' },
  explainers: { name: 'Explainers', desc: 'How things work, in a few clear steps.' },
}

/* The edition's running order, fixed by the editors (story ids). */
const news = NR.stories.filter(s => s.section !== 'opinion' && !s.format)
export const SEVEN = news.slice(0, 7).map(s => s.id)
export const FEATURE = NR.stories.some(s => s.id === 'telescope-array') && !SEVEN.includes('telescope-array') ? 'telescope-array' : news[7].id
export const TOP = news.filter(s => !SEVEN.includes(s.id) && s.id !== FEATURE).slice(0, 6).map(s => s.id)
export const OPINION = NR.stories.filter(s => s.section === 'opinion').map(s => s.id)
export const EXPLAINERS = NR.stories.filter(s => s.format === 'explainer').map(s => s.id)
export const MOST_READ = [...NR.stories].sort((a, b) => b.reads - a.reads).slice(0, 5).map(s => s.id)
export const LIVE_STORY = (NR.stories.find(s => s.live) ?? NR.stories[0]).id
export const TICKER = NR.ticker.map(t => t.story)
export const MARKETS = NR.markets
export const sectionOf = (id: string) => NR.stories.find(s => s.id === id)?.section

export const steps = (s: Story) => s.body.filter(b => typeof b !== 'string' && b.type === 'h' && /^\d+\.\s/.test(b.text)).length

function localize(s: Story, p: Pack | null): LStory {
  const ts = LOAD - s.minsAgo * 60000
  const x = p?.stories[s.id]
  if (!x) return { ...s, ts }
  return {
    ...s, ts,
    title: x.t || s.title,
    dek: x.d || s.dek,
    imageAlt: x.a || s.imageAlt,
    summary: x.s ?? s.summary,
    body: s.body.map((b, i) => {
      const v = x.b?.[i]
      if (v == null) return b
      if (typeof b === 'string') return typeof v === 'string' ? v : v[0]
      if (b.type === 'h') return { ...b, text: typeof v === 'string' ? v : v[0] }
      return { ...b, text: Array.isArray(v) ? v[0] : v, by: Array.isArray(v) ? v[1] : b.by }
    }),
  }
}

function makeFmt(lang: Lang, t: TFunction) {
  const rtf = lang.code === 'en' ? null : new Intl.RelativeTimeFormat(lang.locale, { style: 'short', numeric: 'always' })
  return {
    ago(ts: number) {
      const m = Math.max(0, Math.round((Date.now() - ts) / 60000))
      if (m < 1) return t('justNow')
      if (m < 60) return rtf ? rtf.format(-m, 'minute') : t('minAgo', { n: m })
      const h = Math.floor(m / 60)
      return rtf ? rtf.format(-h, 'hour') : t('hrAgo', { n: h })
    },
    clock: (ts: number) => new Date(ts).toLocaleTimeString(lang.locale, { hour: 'numeric', minute: '2-digit' }),
    date: () => new Date().toLocaleDateString(lang.locale, { weekday: 'long', month: 'long', day: 'numeric' }),
    compact: (n: number) => new Intl.NumberFormat(lang.locale, { notation: 'compact', maximumFractionDigits: 1 }).format(n),
    num: (v: number, d: number) => new Intl.NumberFormat(lang.locale, { minimumFractionDigits: d, maximumFractionDigits: d }).format(v),
  }
}

export type LiveView = LiveItem & { text: string }

interface Content {
  lang: Lang
  pending: boolean
  switchLang: (code: string) => void
  stories: LStory[]
  by: Record<string, LStory>
  author: (id: string) => Author
  sec: (id: string) => { name: string; desc: string }
  market: (id: string, name: string) => string
  live: LiveView[]
  fmt: ReturnType<typeof makeFmt>
  now: number
}

const Ctx = createContext<Content | null>(null)

export function useContent() {
  const c = use(Ctx)
  if (!c) throw new Error('useContent outside provider')
  return c
}

export function ContentProvider({ initialPack, children }: { initialPack: Pack | null; children: ReactNode }) {
  const { t } = useTranslation()
  const storedLang = usePrefs(s => s.lang)
  const setStoredLang = usePrefs(s => s.setLang)
  const show = useToast(s => s.show)
  const [pack, setPack] = useState<Pack | null>(initialPack)
  const [code, setCode] = useState(initialPack ? storedLang : 'en')
  const [pending, startTransition] = useTransition()
  const [now, setNow] = useState(Date.now())
  const [live, setLive] = useState<LiveItem[]>(() => NR.live.map((u, i) => ({ ts: LOAD - u.minsAgo * 60000, key: !!u.key, src: 'live', i })))
  const lang = langOf(code)

  // Language switching is an async React transition: the old language stays on screen until the new pack is ready.
  const switchLang = (next: string) => {
    if (next === code) return
    startTransition(async () => {
      try {
        const p = await loadPack(next)
        await i18n.changeLanguage(next)
        startTransition(() => { setPack(p); setCode(next); setStoredLang(next) })
      } catch {
        show(t('langLoadFail'))
      }
    })
  }

  useEffect(() => {
    const root = document.documentElement
    root.lang = lang.code
    root.dir = lang.dir
    // Phase 1: the Japanese Google Fonts runtime fetch was removed — the site is
    // fully self-hosted. Japanese text falls back to the reader's system fonts.
  }, [lang])

  // Clock for relative times, and new live updates arriving every 45 seconds.
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 30000)
    let q = 0
    const feed = setInterval(() => {
      if (q >= NR.liveQueued.length) return
      const i = q++
      setLive(l => [{ ts: Date.now(), key: true, src: 'queued', i, fresh: true }, ...l.map(u => ({ ...u, key: false, fresh: false }))])
    }, 45000)
    return () => { clearInterval(tick); clearInterval(feed) }
  }, [])

  const value = useMemo<Content>(() => {
    const stories = NR.stories.map(s => localize(s, pack))
    const by = Object.fromEntries(stories.map(s => [s.id, s]))
    return {
      lang, pending, switchLang, stories, by, now,
      author: id => {
        const a = NR.authors[id] ?? { name: '', role: '', bio: '' }
        const x = pack?.authors[id]
        return x ? { name: a.name, role: x.r, bio: x.b } : a
      },
      sec: id => pack?.sections[id] ?? EN_SECTIONS[id] ?? { name: id, desc: '' },
      market: (id, name) => pack?.markets[id] ?? name,
      live: live.map(u => ({ ...u, text: (u.src === 'live' ? pack?.live[u.i] ?? NR.live[u.i]?.text : pack?.queued[u.i] ?? NR.liveQueued[u.i]) ?? '' })),
      fmt: makeFmt(lang, t),
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pack, lang, pending, live, now, t])

  return <Ctx value={value}>{children}</Ctx>
}
