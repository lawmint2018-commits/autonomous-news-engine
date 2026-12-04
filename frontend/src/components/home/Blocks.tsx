import { useState, useActionState } from 'react'
import { t } from '../../i18n/en'
import { useContent } from '../../data/content'
import type { LStory } from '../../data/types'
import { initials } from '../../lib/format'
import { goTo, storyHref } from '../../lib/router'
import { Headline, Kicker, Logo, Meta, Photo } from '../ui'

/* ---------- live coverage band ---------- */
export function LiveBand() {
  const { by, live, fmt, author, liveStory } = useContent()
  const s = liveStory ? by[liveStory] : undefined
  if (!s) return null
  const href = storyHref(s.id)
  return (
    <section className="wrap livebd" aria-labelledby="lv-h">
      <div>
        <span className="tag tag-live">{t('liveCoverage')}</span>
        <h2 id="lv-h">{s.title}</h2>
        <p className="livep-up">{t('updated', { time: fmt.ago(live[0] ? live[0].ts : s.ts) })}. {t('reportingBy', { name: author(s.author).name })}.</p>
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
  const { by, feature } = useContent()
  const f = feature ? by[feature] : undefined
  if (!f) return null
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

/* ---------- opinion ---------- */
export function Opinion() {
  const { by, author, opinion } = useContent()
  if (!opinion.length) return null
  return (
    <section className="opn sec" aria-labelledby="op-h">
      <div className="wrap">
        <div className="mh"><h2 id="op-h">{t('opinion')}</h2><a href="#opinion">{t('allOpinion')}</a></div>
        <div className="op-grid">
          {opinion.map(id => {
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

/* ---------- newsletter (React 19 form action) ---------- */
type NlState = { ok: boolean | null; msg: string }
export function Newsletter() {
  const { by, seven } = useContent()
  const sevenStories: LStory[] = seven.map(id => by[id]).filter(Boolean)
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
            <div className="mail-top"><span><strong>{t('mailFrom')}</strong> {t('mailFromSuffix')}</span><span>{t('mailSubject', { title: sevenStories[0]?.title ?? '' })}</span></div>
            <div className="mail-body">
              <Logo />
              <p className="mail-greet">{t('mailGreet')}</p>
              {sevenStories.slice(0, 5).map((s, k) => <div className="mail-item" key={s.id}><b>{k + 1}</b><span>{s.title}</span></div>)}
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
