import { useState, useActionState } from 'react'
import { useTranslation } from 'react-i18next'
import { EXPLAINERS, FEATURE, LIVE_STORY, MARKETS, MOST_READ, OPINION, SEVEN, TOP, useContent, type LStory } from '../../data/content'
import { goTo, storyHref } from '../../lib/router'
import { Headline, Kicker, Logo, Meta, Photo } from '../ui'

/* ---------- live coverage band ---------- */
export function LiveBand() {
  const { t } = useTranslation()
  const { by, live, fmt, author } = useContent()
  const s = by[LIVE_STORY]
  const href = storyHref(s.id)
  return (
    <section className="wrap livebd" aria-labelledby="lv-h">
      <div>
        <span className="tag tag-live">{t('liveCoverage')}</span>
        <h2 id="lv-h">{t('liveTitle')}</h2>
        <p className="livep-up">{t('updated', { time: fmt.ago(live[0].ts) })}. {t('reportingBy', { name: author(s.author).name })}.</p>
        {s.summary && <ul className="ul-sq">{s.summary.map(x => <li key={x}>{x}</li>)}</ul>}
        <a className="btn btn-solid" href={href} onClick={e => goTo(href, 'live', e)}>{t('followLive')}</a>
      </div>
      <Timeline count={5} />
    </section>
  )
}

export function Timeline({ count }: { count: number }) {
  const { live, fmt } = useContent()
  return (
    <ol className="tl">
      {live.slice(0, count).map(u => (
        <li key={`${u.src}${u.i}`} className={`${u.key ? 'key' : ''} ${u.fresh ? 'fresh' : ''}`}>
          <time>{fmt.clock(u.ts)}</time><p>{u.text}</p>
        </li>
      ))}
    </ol>
  )
}

/* ---------- markets strip ---------- */
const seed = (str: string) => { let h = 2166136261; for (const c of str) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return ((h >>> 0) % 2147483646) + 1 }
function Spark({ id, change }: { id: string; change: number }) {
  let s = seed(id)
  const rnd = () => (s = (s * 16807) % 2147483647) / 2147483647
  const pts: number[] = []
  let v = 0
  for (let k = 0; k < 30; k++) { v += (rnd() - 0.5) * 1.3 + (change > 0 ? 0.14 : -0.14); pts.push(v) }
  const lo = Math.min(...pts), hi = Math.max(...pts)
  const d = pts.map((p, k) => `${k ? 'L' : 'M'}${((k / 29) * 120).toFixed(1)} ${(29 - ((p - lo) / (hi - lo || 1)) * 26).toFixed(1)}`).join('')
  return <svg viewBox="0 0 120 32" preserveAspectRatio="none" aria-hidden="true"><path d={d} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" vectorEffect="non-scaling-stroke" /></svg>
}

export function Markets() {
  const { t } = useTranslation()
  const { fmt, market } = useContent()
  return (
    <section className="mkts" aria-labelledby="mk-h">
      <div className="wrap">
        <div><h2 id="mk-h">{t('markets')}</h2><p>{t('sampleData')}</p></div>
        <ul className="mk-list">
          {MARKETS.map(m => {
            const up = m.change >= 0
            const val = (m.unit === '$' ? '$' : '') + fmt.num(m.value, m.value < 100 ? 2 : 1) + (m.unit === '%' ? '%' : '')
            return (
              <li key={m.id} className={`mk ${up ? 'up' : 'down'}`}>
                <div className="mk-name">{market(m.id, m.name)}</div>
                <div className="mk-row" dir="ltr">
                  <span className="mk-val">{val}</span>
                  <span className="mk-ch"><span className="sr">{up ? t('up') : t('down')}</span>{up ? '▲' : '▼'} {fmt.num(Math.abs(m.change), 2)}{m.unit === '%' ? ' pt' : '%'}</span>
                </div>
                <Spark id={m.id} change={m.change} />
              </li>
            )
          })}
        </ul>
      </div>
    </section>
  )
}

/* ---------- top stories + latest wire ---------- */
export function Front() {
  const { t } = useTranslation()
  const { by, stories, sec, fmt } = useContent()
  const [shown, setShown] = useState(8)
  const [lead, a, b, c, d, e] = TOP.map(id => by[id])
  const wire = [...stories].sort((x, y) => y.ts - x.ts)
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
          {[a, b, c].map(s => (
            <article key={s.id}>
              <Photo s={s} sizes="(max-width: 640px) 100vw, 280px" />
              <Kicker s={s} />
              <Headline s={s} className="h-s" />
              <Meta s={s} save />
            </article>
          ))}
        </div>
        <div className="t-text">
          {[d, e].map(s => (
            <article key={s.id}>
              <Kicker s={s} />
              <Headline s={s} className="h-m" />
              <p className="dek">{s.dek}</p>
              <Meta s={s} />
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
                <a className="w-h" href={storyHref(s.id)}>{s.title}</a>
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
  const { t } = useTranslation()
  const { by } = useContent()
  const f = by[FEATURE]
  return (
    <section className="feat dk" aria-labelledby="ft-h">
      <Photo s={f} sizes="100vw" ratio="" />
      <div className="wrap">
        <article className="feat-in">
          <Kicker s={f} extra={t('feature')} />
          <h2 id="ft-h" className="hl"><a href={storyHref(f.id)}>{f.title}</a></h2>
          <p className="dek">{f.dek}</p>
          <Meta s={f} prefix />
          <a className="btn btn-white" href={storyHref(f.id)}>{t('readFeature')}</a>
        </article>
      </div>
    </section>
  )
}

/* ---------- most read ---------- */
export function MostRead() {
  const { t } = useTranslation()
  const { by, sec, fmt } = useContent()
  return (
    <section className="wrap sec" id="most-read" aria-labelledby="mr-h">
      <div className="mh"><h2 id="mr-h">{t('mostRead')}</h2><p>{t('mostReadSub')}</p></div>
      <ol className="mr5">
        {MOST_READ.map((id, k) => {
          const s = by[id]
          return (
            <li key={id}>
              <span className="mr-n" aria-hidden="true">{k + 1}</span>
              <article>
                <span className="w-sec">{sec(s.section).name}</span>
                <Headline s={s} className="h-s" />
                <p className="mr-reads">{t('reads', { n: fmt.compact(s.reads) })}</p>
              </article>
            </li>
          )
        })}
      </ol>
    </section>
  )
}

/* ---------- opinion ---------- */
export function Opinion() {
  const { t } = useTranslation()
  const { by, author } = useContent()
  const initials = (n: string) => n.split(/\s+/).map(w => w[0] ?? '').join('').slice(0, 2).toUpperCase()
  return (
    <section className="opn sec" aria-labelledby="op-h">
      <div className="wrap">
        <div className="mh"><h2 id="op-h">{t('opinion')}</h2><a href="#opinion">{t('allOpinion')}</a></div>
        <div className="op-grid">
          {OPINION.map(id => {
            const s = by[id]
            const w = author(s.author)
            return (
              <article className="op" key={id}>
                <span className="op-q" aria-hidden="true">“</span>
                <Headline s={s} />
                <p className="dek">{s.dek}</p>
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

/* ---------- explainers ---------- */
export function Explainers() {
  const { t } = useTranslation()
  const { by } = useContent()
  return (
    <section className="wrap sec" aria-labelledby="ex-h">
      <div className="mh"><h2 id="ex-h">{t('explainers')}</h2><a href="#explainers">{t('explainersSub')}</a></div>
      <div className="ex-grid">
        {EXPLAINERS.map(id => {
          const s = by[id]
          return (
            <article key={id}>
              <Photo s={s} sizes="(max-width: 1000px) 50vw, 300px" ratio="r45" />
              <Kicker s={s} />
              <Headline s={s} className="h-s" />
              <p className="dek">{s.dek}</p>
            </article>
          )
        })}
      </div>
    </section>
  )
}

/* ---------- newsletter (React 19 form action) ---------- */
type NlState = { ok: boolean | null; msg: string }
export function Newsletter() {
  const { t } = useTranslation()
  const { by } = useContent()
  const seven: LStory[] = SEVEN.map(id => by[id])
  const [state, action, pending] = useActionState<NlState, FormData>(async (_prev, data) => {
    const email = String(data.get('email') ?? '').trim()
    const freq = String(data.get('freq') ?? 'daily')
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return { ok: false, msg: t('nlBad') }
    await new Promise(r => setTimeout(r, 600))
    return { ok: true, msg: t('nlOk', { email, freq: t(`freq_${freq}`) }) }
  }, { ok: null, msg: '' })

  return (
    <section className="nl sec dk" id="briefing" aria-labelledby="nl-h">
      <div className="wrap">
        <div>
          <h2 id="nl-h">{t('nlTitle')}</h2>
          <p className="nl-lede">{t('nlLede')}</p>
          <form action={action} noValidate>
            <fieldset className="freq">
              <legend className="sr">{t('howOften')}</legend>
              {(['daily', 'weekdays', 'sundays'] as const).map((f, k) => (
                <label key={f}><input type="radio" name="freq" value={f} defaultChecked={k === 0} /><span className="chip">{t(`freq_${f}`)}</span></label>
              ))}
            </fieldset>
            <div className="nl-row">
              <label className="sr" htmlFor="nl-email">{t('email')}</label>
              <input id="nl-email" name="email" type="email" placeholder={t('emailPh')} autoComplete="email" dir="ltr" />
              <button className="btn" type="submit" disabled={pending}>{pending ? t('signingUp') : t('signUp')}</button>
            </div>
            <p className={`nl-note ${state.ok ? 'ok' : ''}`} aria-live="polite">{state.msg || t('nlNote')}</p>
          </form>
        </div>
        <div className="mail-wrap" aria-hidden="true">
          <div className="mail">
            <div className="mail-top"><span><strong>{t('mailFrom')}</strong> {t('mailFromSuffix')}</span><span>{t('mailSubject', { title: seven[0].title })}</span></div>
            <div className="mail-body">
              <Logo />
              <p className="mail-greet">{t('mailGreet')}</p>
              {seven.slice(0, 5).map((s, k) => <div className="mail-item" key={s.id}><b>{k + 1}</b><span>{s.title}</span></div>)}
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
