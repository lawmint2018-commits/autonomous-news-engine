import { useEffect, useRef, useState } from 'react'
import { ALargeSmall, Bookmark, Play, Share2, Square } from 'lucide-react'
import { t } from '../i18n/en'
import { useContent } from '../data/content'
import type { Block, LStory } from '../data/types'
import { dedupBody, initials, keyPoints, shortCredit } from '../lib/format'
import { to } from '../lib/router'
import { Timeline } from '../components/home/Blocks'
import { Headline, Img, Kicker, Mark, Photo, TitleText, useSaveToggle } from '../components/ui'
import { speak, stopSpeech } from '../lib/speech'
import { usePrefs, useSpeech, useToast } from '../state/store'
import { GridCard } from './SectionPage'

/*
 * Reading-progress bar (ported from the previous frontend's
 * Article.jsx Progress at 20bd9dc): a 3px red bar pinned to the
 * top of the viewport, filled in proportion to how far the reader
 * has travelled through the article body (`.body` in the new
 * design, `.story-body` in the old one).
 */
function Progress() {
  const bar = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let raf = 0
    const update = () => {
      raf = 0
      const el = document.querySelector('.body')
      if (!el || !bar.current) return
      const r = el.getBoundingClientRect()
      const total = r.height - window.innerHeight * 0.6
      const p = Math.min(1, Math.max(0, -r.top / Math.max(1, total)))
      bar.current.style.transform = `scaleX(${p})`
    }
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(update)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    update()
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      cancelAnimationFrame(raf)
    }
  }, [])
  return <div className="progress" aria-hidden="true"><i ref={bar} /></div>
}

function Tools({ s, body }: { s: LStory; body: Block[] }) {
  const saved = usePrefs(st => st.saved.includes(s.id))
  const size = usePrefs(st => st.textSize)
  const cycle = usePrefs(st => st.cycleSize)
  const speaking = useSpeech(st => st.speaking) === 'story'
  const show = useToast(st => st.show)
  const toggle = useSaveToggle()

  useEffect(() => () => { if (useSpeech.getState().speaking === 'story') stopSpeech() }, [s.id])

  const listen = () => {
    if (speaking) return stopSpeech()
    // Listen reads the deduped body — the dek and Key points are
    // heard once, in their own places, not again as body text.
    const parts = [`${s.title}.`, s.dek, ...body.map(b => typeof b === 'string' ? b : b.type === 'h' ? `${b.text.replace(/^\d+\.\s+/, '')}.` : `${b.text}${b.by ? `, ${t('saidBy', { by: b.by })}` : ''}`)]
    if (!speak(parts, 'story')) show(t('audioNA'))
  }
  const share = async () => {
    const url = location.href
    if (navigator.share) {
      try {
        await navigator.share({ title: s.title, url })
        return
      } catch (e) {
        // A cancelled share sheet is not a failure — stay quiet.
        // Any other error falls through to the copy-link fallback.
        if (e instanceof DOMException && e.name === 'AbortError') return
      }
    }
    try { await navigator.clipboard.writeText(url); show(t('linkCopied')) }
    catch { show(t('copyFail')) }
  }
  const resize = () => show(t('textSizeIs', { size: t(`size_${cycle()}`) }))

  return (
    <div className="rail" role="toolbar" aria-label={t('storyTools')}>
      <button type="button" className="rail-btn" onClick={listen}>
        <span className="ic">{speaking ? <Square size={14} fill="currentColor" /> : <Play size={16} fill="currentColor" />}</span><span>{speaking ? t('stop') : t('listen')}</span>
      </button>
      <button type="button" className="rail-btn" aria-pressed={saved} onClick={() => toggle(s.id)}>
        <span className="ic"><Bookmark size={17} /></span><span>{saved ? t('savedState') : t('save')}</span>
      </button>
      <button type="button" className="rail-btn" onClick={share}><span className="ic"><Share2 size={17} /></span><span>{t('share')}</span></button>
      <button type="button" className="rail-btn" onClick={resize} aria-label={t('textSizeIs', { size: t(`size_${size}`) })}>
        <span className="ic"><ALargeSmall size={19} /></span><span>{t('textSize')}</span>
      </button>
    </div>
  )
}

function Contents({ heads }: { heads: string[] }) {
  const [active, setActive] = useState(0)
  useEffect(() => {
    const els = heads.map((_, i) => document.getElementById(`sec-${i}`)).filter(Boolean) as HTMLElement[]
    const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) setActive(Number(e.target.id.slice(4))) }), { rootMargin: '-20% 0px -70% 0px' })
    els.forEach(el => io.observe(el))
    return () => io.disconnect()
  }, [heads])
  const jump = (i: number) => document.getElementById(`sec-${i}`)?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  return (
    <>
      <h2>{t('inThisStory')}</h2>
      <ol className="toc">{heads.map((h, i) => <li key={i}><button type="button" aria-current={active === i} onClick={() => jump(i)}>{h}</button></li>)}</ol>
    </>
  )
}

export default function StoryPage({ id }: { id: string }) {
  const { by, stories, author, sec, fmt, live } = useContent()
  const size = usePrefs(st => st.textSize)
  const s = by[id]

  if (!s) {
    return (
      <>
        <title>{`${t('notFound')}: USNews7`}</title>
        <div className="band dk"><div className="wrap sh"><h1>{t('notFound')}</h1></div></div>
        <div className="wrap empty"><p>{t('notFoundText')}</p><a className="btn btn-solid" href="#">{t('goFront')}</a></div>
        <div className="sec pb-0" />
      </>
    )
  }

  const a = author(s.author)
  // Nadeem's byline links to his author page (/author/nadeem/,
  // generated by sitegen). The newsroom byline stays plain.
  const isNadeem = s.author === 'nadeem'
  // Liveness comes from the top-level live array, not the per-story
  // flag (real per-story `live` is always false): the story is live
  // when a live update points at it.
  const isLive = live.some(u => u.story === s.id)
  const liveAt = live.find(u => u.story === s.id)?.ts
  // Render-time dedup (Fix 4, 2026-12-03, ported from Article.jsx):
  // the dek and Key points render once, in their own places — the
  // body's opening is stripped of them, at render time only.
  const points = keyPoints(s)
  const body = dedupBody(s)
  const heads = body.filter(b => typeof b !== 'string' && b.type === 'h').map(b => (b as { text: string }).text.replace(/^\d+\.\s+/, ''))
  const same = stories.filter(x => x.section === s.section && x.id !== s.id)
  const related = [...same, ...[...stories].sort((p, q) => q.ts - p.ts)].filter((x, i, arr) => x.id !== s.id && arr.indexOf(x) === i).slice(0, 3)
  // "Up next": the next-newest story overall, wrapping to the
  // newest when this is the oldest (ported from Article.jsx).
  const sorted = [...stories].sort((p, q) => q.ts - p.ts)
  const next = sorted[(sorted.findIndex(x => x.id === s.id) + 1) % sorted.length]
  const lastP = body.reduce((k, b, i) => (typeof b === 'string' ? i : k), -1)
  let h = 0
  let firstP = true

  return (
    <>
      <title>{`${s.title}: USNews7`}</title>
      <Progress />
      <div className="band art-band">
        <div className="ag">
          <header className="art-head">
            <nav className="crumbs" aria-label={t('breadcrumb')}><a href="#">{t('home')}</a><span aria-hidden="true">/</span><a href={to.section(s.section)}>{sec(s.section).name}</a></nav>
            <Kicker s={s} live={isLive} liveLabel={t('liveUpdates')} />
            <h1><TitleText title={s.title} /></h1>
            <p className="art-dek">{s.dek}</p>
            <div className="byline">
              <span className="mono" aria-hidden="true">{initials(a.name)}</span>
              <div className="byline-who"><strong>{isNadeem ? <>{t('by', { name: '' }).trimEnd()}{' '}<a href="/author/nadeem/">{a.name}</a></> : t('by', { name: a.name })}</strong><span>{a.role}</span></div>
              <div className="byline-when">
                {isLive ? t('updated', { time: fmt.ago(liveAt ?? s.ts) }) : t('published', { time: fmt.ago(s.ts) })}<br />{t('minRead', { n: s.readMins })}
              </div>
            </div>
          </header>
        </div>
      </div>
      <article className="ag art">
        {s.image && (
          <figure className="art-fig">
            <Photo s={s} sizes="(max-width: 1240px) 100vw, 1240px" ratio="r169" eager />
            {s.imageCredit && <figcaption>{shortCredit(s.imageCredit)}</figcaption>}
          </figure>
        )}
        <Tools s={s} body={body} />
        <div className="body" data-size={size}>
          {points.length > 0 && (
            <section className="kp" aria-label={t('keyPoints')}>
              <h2>{t('keyPoints')}</h2>
              <ul className="ul-sq">{points.map(x => <li key={x}>{x}</li>)}</ul>
            </section>
          )}
          {body.map((b, i) => {
            if (typeof b === 'string') {
              // Phase 8 (A6.4/A6.12): the drop cap is a designed
              // initial — it only applies when the opener starts
              // with a letter (after skipping leading quote marks)
              // AND is long enough (155+ chars, ~3 lines). A numeral
              // opener ("2026's …", "14 French …") rendered as a
              // stray giant figure — the audit saw a date as a giant
              // red "4,". A 2-line opener lets the 4.6em float intrude
              // into paragraph 2. Mirrors the static
              // _dropcap_class guard in build.py.
              const startsWithLetter = firstP
                && b.length >= 155
                && /^[A-Za-z]/.test(b.replace(/^['"‘“]+/, ''))
              const cls = startsWithLetter ? 'first' : undefined
              firstP = false
              return <p key={i} className={cls}>{b}{i === lastP && <Mark className="endmark" />}</p>
            }
            if (b.type === 'h') {
              const m = b.text.match(/^(\d+)\.\s+(.*)$/)
              const hid = `sec-${h++}`
              return m
                ? <h2 key={i} id={hid} className="art-h step"><span className="step-n">{m[1]}</span><span>{m[2]}</span></h2>
                : <h2 key={i} id={hid} className="art-h">{b.text}</h2>
            }
            // Real data never emits quote blocks (newsroom.py never
            // produces one), so this branch simply never renders —
            // nothing is invented here.
            return (
              <figure key={i} className="pull">
                <blockquote><p>{b.text}</p></blockquote>
                {b.by && <figcaption>{b.by}</figcaption>}
              </figure>
            )
          })}
          {isLive && (
            <section className="lb" id="live" aria-labelledby="lb-h">
              <span className="tag tag-live">{t('live')}</span>
              <h2 id="lb-h"><TitleText title={s.title} /></h2>
              <p className="livep-up">{t('updated', { time: fmt.ago(liveAt ?? s.ts) })}</p>
              <Timeline count={99} onlyStory={s.id} />
            </section>
          )}
          <div className="author">
            <span className="mono" aria-hidden="true">{initials(a.name)}</span>
            <div><strong>{isNadeem ? <a href="/author/nadeem/">{a.name}</a> : a.name}</strong><span>{a.role}</span><p>{a.bio}</p></div>
          </div>
        </div>
        <aside className="aside">
          {heads.length >= 2 ? <Contents heads={heads} /> : (
            <>
              <h2>{t('moreIn', { name: sec(s.section).name })}</h2>
              <ul className="mini">{(same.length ? same : related).slice(0, 3).map(x => <li key={x.id}><article><Kicker s={x} /><Headline s={x} className="h-s" /></article></li>)}</ul>
            </>
          )}
        </aside>
      </article>
      <section className="rel sec" aria-labelledby="rel-h">
        <div className="wrap">
          {/* Phase 8 (A6.5): the aside already shows "More in
              {section}" (mini list) when the story has fewer than
              2 subheads — the bottom section must not repeat the
              same heading. It says "Read next" then; "More in" is
              used only when the aside shows the contents list. */}
          <div className="mh"><h2 id="rel-h">{same.length && heads.length >= 2 ? t('moreIn', { name: sec(s.section).name }) : t('readNext')}</h2><a href={to.section(s.section)}>{t('allSection', { name: sec(s.section).name })}</a></div>
          <div className="grid3 p-0">{related.map(x => <GridCard key={x.id} s={x} />)}</div>
        </div>
      </section>
      {/* With a single story in the newsroom, "next" IS this story —
          a link to itself that does nothing when tapped. Hide it. */}
      {next && next.id !== s.id && (
        <a className="nextup" href={to.story(next.id)}>
          <div className="nextup-text">
            <p className="nextup-label">{t('upNext')}</p>
            <p className="nextup-title"><TitleText title={next.title} /></p>
            <p className="nextup-dek">{next.dek}</p>
          </div>
          {next.image && <div className="nextup-photo"><Img s={next} sizes="(max-width: 760px) 100vw, 40vw" /></div>}
        </a>
      )}
    </>
  )
}
