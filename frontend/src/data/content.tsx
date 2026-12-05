import { createContext, use, useEffect, useMemo, useState, type ReactNode } from 'react'
import { FALLBACK_AUTHOR, getNewsroom, onNewsroomUpdate, retryNewsroom, startLivePolling } from '../lib/api'
import { adaptNewsroom, type AdaptedNewsroom } from './adapter'
import { sectionById } from './sections'
import { t } from '../i18n/en'
import type { Author, LiveItem, LStory } from './types'

export { SECTION_IDS, TOPIC_IDS } from './sections'

export const steps = (s: LStory) => s.body.filter(b => typeof b !== 'string' && b.type === 'h' && /^\d+\.\s/.test(b.text)).length

function makeFmt() {
  const rtfDay = new Intl.RelativeTimeFormat('en', { numeric: 'auto', style: 'short' })
  return {
    ago(ts: number) {
      const m = Math.max(0, Math.round((Date.now() - ts) / 60000))
      if (m < 1) return t('justNow')
      if (m < 60) return t('minAgo', { n: m })
      const h = Math.floor(m / 60)
      if (h < 24) return t('hrAgo', { n: h })
      // Real stories can be days old; the demo's formatter stopped at hours.
      return rtfDay.format(-Math.round(h / 24), 'day')
    },
    clock: (ts: number) => new Date(ts).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' }),
    date: () => new Date().toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' }),
    compact: (n: number) => new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(n),
  }
}

export type LiveView = LiveItem & { text: string }

interface Content {
  stories: LStory[]
  by: Record<string, LStory>
  author: (id: string) => Author
  sec: (id: string) => { name: string; desc: string }
  sectionOf: (id: string) => string | undefined
  live: LiveView[]
  liveStory: string | null
  seven: string[]
  feature: string | null
  top: string[]
  opinion: string[]
  latest: string[]
  ticker: string[]
  fmt: ReturnType<typeof makeFmt>
  now: number
}

const Ctx = createContext<Content | null>(null)

export function useContent() {
  const c = use(Ctx)
  if (!c) throw new Error('useContent outside provider')
  return c
}

export function ContentProvider({ children }: { children: ReactNode }) {
  const [adapted, setAdapted] = useState<AdaptedNewsroom | null>(null)
  const [failed, setFailed] = useState(false)
  const [now, setNow] = useState(Date.now())
  const [live, setLive] = useState<LiveItem[]>([])

  const applyLive = (a: AdaptedNewsroom) => {
    // The story id rides along so an article page can tell whether
    // the live wire points at it (per-story `live` is always false
    // in real data — liveness comes from this array, not the flag).
    setLive(a.live.map((u, i) => ({ ts: Date.now() - u.minsAgo * 60000, key: !!u.key, src: 'live' as const, i, story: u.story })))
  }

  // Load the real newsroom (fast path + fallback, see lib/api) and
  // re-fetch every 2 minutes while the page is open.
  useEffect(() => {
    let alive = true
    getNewsroom()
      .then((raw) => {
        if (!alive) return
        const a = adaptNewsroom(raw)
        setAdapted(a)
        applyLive(a)
      })
      .catch(() => {
        if (alive) setFailed(true)
      })
    const off = onNewsroomUpdate(() => {
      getNewsroom()
        .then((raw) => {
          if (!alive) return
          const a = adaptNewsroom(raw)
          setAdapted(a)
          applyLive(a)
        })
        .catch(() => {
          /* keep showing the current data on a failed poll */
        })
    })
    const stop = startLivePolling()
    return () => {
      alive = false
      off()
      stop()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Clock for relative times, and new live updates arriving every 45 seconds.
  // The real liveQueued is empty, so the drip does nothing until the
  // newsroom ever queues an update — the mechanism is kept, nothing is invented.
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 30000)
    let q = 0
    const feed = setInterval(() => {
      if (!adapted || q >= adapted.liveQueued.length) return
      const i = q++
      setLive(l => [{ ts: Date.now(), key: true, src: 'queued', i, fresh: true }, ...l.map(u => ({ ...u, key: false, fresh: false }))])
    }, 45000)
    return () => { clearInterval(tick); clearInterval(feed) }
  }, [adapted])

  const value = useMemo<Content | null>(() => {
    if (!adapted) return null
    const by = Object.fromEntries(adapted.stories.map(s => [s.id, s]))
    return {
      stories: adapted.stories,
      by,
      now,
      author: id => adapted.authors[id] ?? FALLBACK_AUTHOR,
      sec: id => {
        const s = sectionById[id]
        return s ? { name: s.name, desc: s.blurb } : { name: id, desc: '' }
      },
      sectionOf: id => by[id]?.section,
      live: live.map(u => ({ ...u, text: (u.src === 'live' ? adapted.live[u.i]?.text : adapted.liveQueued[u.i]) ?? '' })),
      liveStory: adapted.liveStory,
      seven: adapted.seven,
      feature: adapted.feature,
      top: adapted.top,
      opinion: adapted.opinion,
      latest: adapted.latest,
      ticker: adapted.tickerIds,
      fmt: makeFmt(),
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adapted, live, now])

  useEffect(() => {
    document.documentElement.lang = 'en'
    document.documentElement.dir = 'ltr'
  }, [])

  if (!value) {
    if (failed) {
      return (
        <div className="wrap empty">
          <p>Newsroom data is unavailable right now.</p>
          <button type="button" className="btn btn-solid" onClick={() => { retryNewsroom(); location.reload() }}>Try again</button>
        </div>
      )
    }
    return <div className="loading" aria-busy="true" />
  }

  return <Ctx value={value}>{children}</Ctx>
}
