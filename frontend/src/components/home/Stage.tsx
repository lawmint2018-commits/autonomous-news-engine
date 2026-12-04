import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from 'react'
import { preload } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ChevronLeft, ChevronRight, Headphones, Pause, Play, Square } from 'lucide-react'
import { SEVEN, useContent } from '../../data/content'
import { storyHref } from '../../lib/router'
import { speak, stopSpeech } from '../../lib/speech'
import { useSpeech, useToast, useUI } from '../../state/store'
import { FOCUS, Img, imgSrc, Kicker, Mark, SaveButton } from '../ui'

/** Today's 7 as a screening: one story at a time, full bleed, with a numbered progress rail. */
export function Stage() {
  const { t } = useTranslation()
  const { by, sec, author, live, lang, fmt } = useContent()
  const reduce = useReducedMotion()
  const i = useUI(s => s.slide)
  const setSlide = useUI(s => s.setSlide)
  const [paused, setPaused] = useState(!!reduce)
  const [off, setOff] = useState(false)
  const speaking = useSpeech(s => s.speaking)
  const part = useSpeech(s => s.part)
  const show = useToast(s => s.show)
  const ref = useRef<HTMLElement>(null)
  const swipe = useRef<{ x: number; y: number } | null>(null)

  const items = SEVEN.map(id => by[id])
  const n = items.length
  const go = (k: number) => setSlide(((k % n) + n) % n)
  const cur = items[i]
  const next = items[(i + 1) % n]
  const briefing = speaking === 'brief'

  // Warm the next photograph so the cross-fade never waits on the network (React 19 resource preloading).
  const nx = imgSrc(next.image)
  preload(nx.src, { as: 'image', imageSrcSet: nx.srcSet, imageSizes: '100vw' })

  useEffect(() => {
    const io = new IntersectionObserver(([e]) => setOff(!e.isIntersecting), { threshold: 0.25 })
    if (ref.current) io.observe(ref.current)
    return () => io.disconnect()
  }, [])

  // While the briefing is read aloud, the stage follows the voice.
  useEffect(() => {
    if (briefing && part >= 1 && part <= n) setSlide(part - 1)
  }, [briefing, part, n, setSlide])

  useEffect(() => () => { if (useSpeech.getState().speaking === 'brief') stopSpeech() }, [])

  const toggleBrief = () => {
    if (briefing) return stopSpeech()
    const parts = [t('briefIntro', { date: fmt.date() }), ...items.map((s, k) => `${t('briefNum', { n: k + 1 })} ${s.title}. ${s.dek}`), t('briefOutro')]
    if (!speak(parts, 'brief', lang.speech)) show(t('audioNA'))
  }

  const flip = lang.dir === 'rtl' ? -1 : 1
  const onDown = (e: PointerEvent) => { if (e.pointerType !== 'mouse') swipe.current = { x: e.clientX, y: e.clientY } }
  const onUp = (e: PointerEvent) => {
    const s = swipe.current
    swipe.current = null
    if (!s) return
    const dx = e.clientX - s.x
    if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(e.clientY - s.y) * 1.5) go(i + (dx < 0 ? 1 : -1) * flip)
  }
  const onRailKey = (e: KeyboardEvent) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return
    e.preventDefault()
    const k = i + (e.key === 'ArrowRight' ? 1 : -1) * flip
    go(k)
    requestAnimationFrame(() => ref.current?.querySelector<HTMLButtonElement>(`[data-slide="${((k % n) + n) % n}"]`)?.focus())
  }

  const latest = live[0]
  const a = author(cur.author)

  return (
    <section ref={ref} id="today" className={`stage dk ${paused || briefing ? 'paused' : ''} ${off ? 'off' : ''}`}
      aria-roledescription="carousel" aria-label={t('todays7')} onPointerDown={onDown} onPointerUp={onUp}>
      <div className="stage-media" aria-hidden="true">
        <AnimatePresence initial={false}>
          <motion.div key={cur.id} className="sm" style={{ '--fp': FOCUS[cur.image] ?? '50% 50%' } as CSSProperties}
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 1.1, ease: 'easeInOut' }}>
            <Img s={cur} sizes="100vw" eager />
          </motion.div>
        </AnimatePresence>
      </div>
      <div className="stage-shade" />

      <div className="wrap stage-in">
        <div className="stage-top">
          <h1 className="stage-title">
            {t('todaysA') && <span>{t('todaysA')}</span>}<Mark /><span className="sr">7</span>{t('todaysB') && <span>{t('todaysB')}</span>}
            <span className="stage-date">{fmt.date()}</span>
          </h1>
          <div className="stage-ctl">
            <button type="button" className="glass" onClick={toggleBrief} aria-pressed={briefing} aria-label={briefing ? t('stopBrief') : t('listenBrief')}>
              {briefing ? <Square size={15} fill="currentColor" /> : <Headphones size={18} />}
              <span className="lbl">{briefing ? t('stop') : t('listen')}</span>{!briefing && <small>{t('listenLen')}</small>}
            </button>
            <button type="button" className="glass round" onClick={() => go(i - 1)} aria-label={t('prev')}><ChevronLeft size={20} className="flip" /></button>
            <button type="button" className="glass round" onClick={() => go(i + 1)} aria-label={t('next')}><ChevronRight size={20} className="flip" /></button>
            <button type="button" className="glass round" onClick={() => setPaused(p => !p)} aria-pressed={paused} aria-label={paused ? t('play') : t('pause')}>
              {paused ? <Play size={16} fill="currentColor" /> : <Pause size={16} fill="currentColor" />}
            </button>
          </div>
        </div>

        <div className="stage-mid">
          <div className="stage-copy">
            <AnimatePresence mode="wait" initial={false}>
              <motion.div key={cur.id + lang.code} className="sc" initial={{ opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.5, ease: [0.2, 0.7, 0.2, 1] }}>
                <span className="big-n" aria-hidden="true">{i + 1}</span>
                <div>
                  <Kicker s={cur} liveLabel={t('liveCoverage')} />
                  <h2 className="stage-h"><a href={storyHref(cur.id)}><span className="sr">{t('storyOf', { n: i + 1, total: n })}: </span>{cur.title}</a></h2>
                  <p className="stage-dek">{cur.dek}</p>
                  <div className="meta">
                    <span className="by">{t('by', { name: a.name })}</span>
                    <time>{fmt.ago(cur.ts)}</time>
                    <span>{t('minRead', { n: cur.readMins })}</span>
                  </div>
                  {cur.live && latest && <p className="stage-live"><b>{fmt.ago(latest.ts)}</b><span>{latest.text}</span></p>}
                  <div className="stage-btns">
                    <a className="btn btn-white" href={storyHref(cur.id)}>{cur.live ? t('followStory') : t('readStory')}</a>
                    <SaveButton s={cur} label className="btn-glass" />
                  </div>
                </div>
              </motion.div>
            </AnimatePresence>
          </div>
          <button type="button" className="upnext" onClick={() => go(i + 1)} aria-label={`${t('upNext')}: ${next.title}`}>
            <span className="un-top"><span>{t('upNext')}</span><span dir="ltr">{((i + 1) % n) + 1} / {n}</span></span>
            <span className="un-img"><Img s={next} sizes="280px" /></span>
            <span className="un-sec">{sec(next.section).name}</span>
            <span className="un-t">{next.title}</span>
          </button>
        </div>

        <ol className="rail7" aria-label={t('sevenList')} onKeyDown={onRailKey}
          onAnimationEnd={e => { if (e.animationName === 'fill') go(i + 1) }}>
          {items.map((s, k) => (
            <li key={s.id}>
              <button type="button" data-slide={k} aria-current={k === i} aria-label={`${k + 1}. ${s.title}`} className={k < i ? 'done' : ''} onClick={() => go(k)}>
                <span className="bar"><i /></span>
                <span className="r-n">{k + 1}</span>
                <span className="r-sec">{sec(s.section).name}</span>
                <span className="r-t">{s.title}</span>
              </button>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}
