import { useState } from 'react'
import { t } from '../../i18n/en'
import { useContent } from '../../data/content'
import { completeSummary, initials, isSameText } from '../../lib/format'
import { goTo, storyHref, to } from '../../lib/router'
import { Headline, Kicker, Meta, Photo, TitleText } from '../ui'

/* ---------- live coverage band ---------- */
export function LiveBand() {
  const { by, live, fmt, author, liveStory } = useContent()
  const s = liveStory ? by[liveStory] : undefined
  if (!s) return null
  const href = storyHref(s.id)
  const points = completeSummary(s)
  return (
    <section className="wrap livebd" aria-labelledby="lv-h">
      <div>
        {/* Phase 8 (A3.2): the band is headed by the story title no
            longer — a live band is headed by live coverage. The H2
            reads "Live coverage"; the story title is a linked
            sub-line under it, then the update line, the summary
            bullets and the Follow button. The "Live coverage" pill
            is gone with the old heading — it would repeat the H2's
            words verbatim directly above it. */}
        <h2 id="lv-h">{t('liveCoverage')}</h2>
        <p className="live-story"><a href={href} onClick={e => goTo(href, 'live', e)}><TitleText title={s.title} /></a></p>
        <p className="livep-up">{t('updated', { time: fmt.ago(live[0] ? live[0].ts : s.ts) })}. {t('reportingBy', { name: author(s.author).name })}.</p>
        {points.length > 0 && <ul className="ul-sq">{points.map(x => <li key={x}>{x}</li>)}</ul>}
        <a className="btn btn-solid" href={href} onClick={e => goTo(href, 'live', e)}>{t('followLive')}</a>
      </div>
      <Timeline count={5} />
    </section>
  )
}

export function Timeline({ count, onlyStory }: { count: number; onlyStory?: string }) {
  const { live, fmt } = useContent()
  // An inline panel for one story shows only that story's updates
  // (queued items have no story yet — they are new updates for the
  // live story, so they stay). Without a filter, the whole wire shows.
  const items = onlyStory ? live.filter(u => u.story === onlyStory || u.src === 'queued') : live
  return (
    <ol className="tl">
      {items.slice(0, count).map(u => (
        <li key={`${u.src}${u.i}`} className={`${u.key ? 'key' : ''} ${u.fresh ? 'fresh' : ''}`}>
          <time>{fmt.clock(u.ts)}</time><p>{u.text}</p>
        </li>
      ))}
    </ol>
  )
}

/* ---------- top stories + latest wire ---------- */
export function Front() {
  const { by, sec, fmt, top, latest } = useContent()
  const [shown, setShown] = useState(8)
  const items = top.map(id => by[id]).filter(Boolean)
  const [lead, ...rest] = items
  const row = rest.slice(0, 3)
  const text = rest.slice(3, 5)
  const wire = latest.map(id => by[id]).filter(Boolean)
  if (!lead) return null
  return (
    <section className="wrap sec front" aria-labelledby="top-h">
      <div className="front-main">
        <div className="mh"><h2 id="top-h">{t('topStories')}</h2><p>{t('topSub')}</p></div>
        <article className="t-lead">
          <Photo s={lead} sizes="(max-width: 1000px) 100vw, 480px" />
          <div>
            <Kicker s={lead} />
            <Headline s={lead} className="h-l" />
            <p className="dek">{lead.dek}</p>
            <Meta s={lead} save />
          </div>
        </article>
        <div className="t-row">
          {row.map(s => (
            <article key={s.id}>
              <Photo s={s} sizes="(max-width: 640px) 100vw, 280px" />
              <Kicker s={s} />
              <Headline s={s} className="h-s" />
              {/* Phase 8 (A4.1): the row cards had no excerpt while
                  the lead and the text cards did — every Top story
                  card shows its dek now, or none would. */}
              <p className="dek">{s.dek}</p>
              <Meta s={s} save />
            </article>
          ))}
        </div>
        <div className="t-text">
          {text.map(s => (
            <article key={s.id}>
              <Kicker s={s} />
              <Headline s={s} className="h-m" />
              <p className="dek">{s.dek}</p>
              {/* Phase 8 (A4.2): the text cards had no bookmark
                  while the lead and row cards did — one bookmark
                  position (end of the byline row) on all cards. */}
              <Meta s={s} save />
            </article>
          ))}
        </div>
      </div>
      <aside className="wire" id="latest" aria-labelledby="lt-h">
        <div className="mh"><h2 id="lt-h">{t('latest')}</h2><p className="wire-live"><span className="dot" />{t('latestSub')}</p></div>
        <ol className="wire-list">
          {wire.slice(0, shown).map(s => (
            <li key={s.id}>
              <time>{fmt.clock(s.ts)}</time>
              <div>
                <span className="w-sec">{sec(s.section).name}</span>
                <a className="w-h" href={storyHref(s.id)}><TitleText title={s.title} /></a>
              </div>
            </li>
          ))}
        </ol>
        {shown < wire.length && <button type="button" className="btn btn-line more" onClick={() => setShown(v => v + 8)}>{t('showMore')}</button>}
      </aside>
    </section>
  )
}

/* ---------- full-bleed feature ---------- */
export function Feature() {
  const { by, feature } = useContent()
  const f = feature ? by[feature] : undefined
  if (!f) return null
  return (
    <section className="feat dk" aria-labelledby="ft-h">
      <Photo s={f} sizes="100vw" ratio="" />
      <div className="wrap">
        <article className="feat-in">
          <Kicker s={f} extra={t('feature')} />
          <h2 id="ft-h" className="hl"><a href={storyHref(f.id)}><TitleText title={f.title} /></a></h2>
          <p className="dek">{f.dek}</p>
          <Meta s={f} prefix />
          <a className="btn btn-white" href={storyHref(f.id)}>{t('readFeature')}</a>
        </article>
      </div>
    </section>
  )
}

/* ---------- opinion ---------- */
export function Opinion() {
  const { by, author, opinion } = useContent()
  if (!opinion.length) return null
  return (
    <section className="opn sec" aria-labelledby="op-h">
      <div className="wrap">
        <div className="mh"><h2 id="op-h">{t('opinion')}</h2><a href={to.section('opinion')}>{t('allOpinion')}</a></div>
        <div className="op-grid">
          {opinion.map(id => {
            const s = by[id]
            const w = author(s.author)
            return (
              <article className="op" key={id}>
                <span className="op-q" aria-hidden="true">“</span>
                <Headline s={s} />
                {/* Phase 8 (A4.9): a standfirst that repeats the
                    headline adds nothing — hide it (the same dedup
                    the Key Points panel already does). Near-duplicates
                    count too: a Mode A dek often drops a prefix
                    ("The Guardian view …" vs "The view …") while
                    repeating the rest word for word. */}
                {s.dek && !isSameText(s.dek, s.title) && <p className="dek">{s.dek}</p>}
                <div className="op-who">
                  <span className="mono" aria-hidden="true">{initials(w.name)}</span>
                  <div><strong>{w.name}</strong><span>{w.role}</span></div>
                </div>
              </article>
            )
          })}
        </div>
      </div>
    </section>
  )
}

