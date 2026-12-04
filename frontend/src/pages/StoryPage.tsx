import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ALargeSmall, Bookmark, Play, Share2, Square } from 'lucide-react'
import { useContent, type LStory } from '../data/content'
import { Timeline } from '../components/home/Blocks'
import { Headline, Kicker, Mark, Photo, useSaveToggle } from '../components/ui'
import { speak, stopSpeech } from '../lib/speech'
import { usePrefs, useSpeech, useToast } from '../state/store'
import { GridCard } from './SectionPage'

const initials = (n: string) => n.split(/\s+/).map(w => w[0] ?? '').join('').slice(0, 2).toUpperCase()

function Tools({ s }: { s: LStory }) {
  const { t } = useTranslation()
  const { lang } = useContent()
  const saved = usePrefs(st => st.saved.includes(s.id))
  const size = usePrefs(st => st.textSize)
  const cycle = usePrefs(st => st.cycleSize)
  const speaking = useSpeech(st => st.speaking) === 'story'
  const show = useToast(st => st.show)
  const toggle = useSaveToggle()

  useEffect(() => () => { if (useSpeech.getState().speaking === 'story') stopSpeech() }, [s.id])

  const listen = () => {
    if (speaking) return stopSpeech()
    const parts = [`${s.title}.`, s.dek, ...s.body.map(b => typeof b === 'string' ? b : b.type === 'h' ? `${b.text.replace(/^\d+\.\s+/, '')}.` : `${b.text}${b.by ? `, ${t('saidBy', { by: b.by })}` : ''}`)]
    if (!speak(parts, 'story', lang.speech)) show(t('audioNA'))
  }
  const share = () => {
    try { navigator.clipboard.writeText(location.href).then(() => show(t('linkCopied')), () => show(t('copyFail'))) }
    catch { show(t('copyFail')) }
  }
  const resize = () => show(t('textSizeIs', { size: t(`size_${cycle()}`) }))

  return (
    <div className="rail" role="toolbar" aria-label={t('storyTools')}>
      <button type="button" className="rail-btn" aria-pressed={speaking} onClick={listen}>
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
  const { t } = useTranslation()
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
  const { t } = useTranslation()
  const { by, stories, author, sec, fmt, live, lang } = useContent()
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
  const heads = s.body.filter(b => typeof b !== 'string' && b.type === 'h').map(b => (b as { text: string }).text.replace(/^\d+\.\s+/, ''))
  const same = stories.filter(x => x.section === s.section && x.id !== s.id)
  const related = [...same, ...[...stories].sort((p, q) => q.reads - p.reads)].filter((x, i, arr) => x.id !== s.id && arr.indexOf(x) === i).slice(0, 3)
  const lastP = s.body.reduce((k, b, i) => (typeof b === 'string' ? i : k), -1)
  let h = 0
  let firstP = true

  return (
    <>
      <title>{`${s.title}: USNews7`}</title>
      <div className="band dk art-band">
        <div className="ag">
          <header className="art-head">
            <nav className="crumbs" aria-label={t('breadcrumb')}><a href="#">{t('home')}</a><span aria-hidden="true">/</span><a href={`#${s.section}`}>{sec(s.section).name}</a></nav>
            <Kicker s={s} liveLabel={t('liveUpdates')} />
            <h1>{s.title}</h1>
            <p className="art-dek">{s.dek}</p>
            <div className="byline">
              <span className="mono" aria-hidden="true">{initials(a.name)}</span>
              <div className="byline-who"><strong>{t('by', { name: a.name })}</strong><span>{a.role}</span></div>
              <div className="byline-when">
                {s.live ? t('updated', { time: fmt.ago(live[0].ts) }) : t('published', { time: fmt.ago(s.ts) })}<br />{t('minRead', { n: s.readMins })}
                {lang.code !== 'en' && <><br /><span className="xl">{t('translatedNote')}</span></>}
              </div>
            </div>
          </header>
        </div>
      </div>
      <article className="ag art">
        <figure className="art-fig">
          <Photo s={s} sizes="(max-width: 1240px) 100vw, 1240px" ratio="r169" eager />
          <figcaption>{s.imageAlt}. {t('samplePhoto')}</figcaption>
        </figure>
        <Tools s={s} />
        <div className="body" data-size={size}>
          {s.summary && (
            <section className="kp" aria-label={t('keyPoints')}>
              <h2>{t('keyPoints')}</h2>
              <ul className="ul-sq">{s.summary.map(x => <li key={x}>{x}</li>)}</ul>
            </section>
          )}
          {s.body.map((b, i) => {
            if (typeof b === 'string') {
              const cls = firstP ? 'first' : undefined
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
            return (
              <figure key={i} className="pull">
                <blockquote><p>{b.text}</p></blockquote>
                {b.by && <figcaption>{b.by}</figcaption>}
              </figure>
            )
          })}
          {s.live && (
            <section className="lb" id="live" aria-labelledby="lb-h">
              <span className="tag tag-live">{t('live')}</span>
              <h2 id="lb-h">{t('liveTitle')}</h2>
              <p className="livep-up">{t('updated', { time: fmt.ago(live[0].ts) })}</p>
              <Timeline count={99} />
            </section>
          )}
          <div className="author">
            <span className="mono" aria-hidden="true">{initials(a.name)}</span>
            <div><strong>{a.name}</strong><span>{a.role}</span><p>{a.bio}</p></div>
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
          <div className="mh"><h2 id="rel-h">{same.length ? t('moreFrom', { name: sec(s.section).name }) : t('readNext')}</h2><a href={`#${s.section}`}>{t('allSection', { name: sec(s.section).name })}</a></div>
          <div className="grid3 p-0">{related.map(x => <GridCard key={x.id} s={x} />)}</div>
        </div>
      </section>
    </>
  )
}
