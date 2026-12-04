import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog, DropdownMenu } from 'radix-ui'
import { motion } from 'motion/react'
import { Bookmark, Check, ChevronDown, Globe, Search, X } from 'lucide-react'
import { LIVE_STORY, SECTION_IDS, TICKER, useContent } from '../data/content'
import { LANGS } from '../i18n/langs'
import { goTo, storyHref } from '../lib/router'
import { useUI } from '../state/store'
import { Img, Logo, SavedCount } from './ui'

const liveHref = storyHref(LIVE_STORY)

/* ---------- language picker ---------- */
export function LanguageMenu({ compact }: { compact?: boolean }) {
  const { t } = useTranslation()
  const { lang, switchLang, pending } = useContent()
  return (
    <DropdownMenu.Root dir={lang.dir} modal={false}>
      <DropdownMenu.Trigger asChild>
        <button type="button" className={compact ? 'ibtn' : 'lang-btn'} aria-label={t('languageAria', { lang: lang.name })} aria-busy={pending}>
          <Globe size={compact ? 16 : 17} strokeWidth={1.9} />
          {!compact && <span className="lang-cur">{pending ? t('loadingLang') : lang.name}</span>}
          {!compact && <ChevronDown size={15} className="lang-chev" />}
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content className="lang-pop" sideOffset={10} align="end" collisionPadding={12}>
          <DropdownMenu.Label className="lang-label">{t('language')}</DropdownMenu.Label>
          <DropdownMenu.RadioGroup value={lang.code} onValueChange={switchLang}>
            {LANGS.map(l => (
              <DropdownMenu.RadioItem key={l.code} value={l.code} className="lang-item">
                <span className="li-name" lang={l.code}>{l.name}</span>
                <span className="li-en">{l.english}</span>
                <DropdownMenu.ItemIndicator className="li-check"><Check size={16} /></DropdownMenu.ItemIndicator>
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  )
}

/* ---------- header: masthead + sticky section bar ---------- */
export function Header({ current, reading }: { current: string; reading: boolean }) {
  const { t } = useTranslation()
  const { sec } = useContent()
  const setSearch = useUI(s => s.setSearch)
  const setMenu = useUI(s => s.setMenu)
  const mastRef = useRef<HTMLElement>(null)
  const navRef = useRef<HTMLElement>(null)
  const linksRef = useRef<HTMLDivElement>(null)
  const [stuck, setStuck] = useState(false)

  useEffect(() => {
    const io = new IntersectionObserver(([e]) => setStuck(!e.isIntersecting))
    if (mastRef.current) io.observe(mastRef.current)
    return () => io.disconnect()
  }, [])

  // Reading progress along the story body.
  useEffect(() => {
    if (!reading) return
    const onScroll = () => {
      const b = document.querySelector('.art .body')
      if (!b || !navRef.current) return
      const r = b.getBoundingClientRect()
      const p = Math.min(1, Math.max(0, (innerHeight * 0.35 - r.top) / Math.max(1, r.height - innerHeight * 0.4)))
      navRef.current.style.setProperty('--p', p.toFixed(4))
    }
    onScroll()
    addEventListener('scroll', onScroll, { passive: true })
    return () => removeEventListener('scroll', onScroll)
  }, [reading, current])

  // Keep the current section in view on narrow screens.
  useEffect(() => {
    const box = linksRef.current
    const a = box?.querySelector<HTMLElement>('[aria-current="page"]')
    if (box && a && box.scrollWidth > box.clientWidth) a.scrollIntoView({ block: 'nearest', inline: 'center' })
  }, [current])

  const links = [{ id: 'home', href: '#', name: t('home') }, ...SECTION_IDS.map(id => ({ id, href: `#${id}`, name: sec(id).name }))]

  return (
    <>
      <header className="top dk" ref={mastRef}>
        <div className="wrap top-in">
          <div className="top-l">
            <button type="button" className="menu-btn" onClick={() => setMenu(true)} aria-haspopup="dialog">
              <span className="burger" aria-hidden="true"><i /><i /><i /></span><span className="mb-l">{t('menu')}</span>
            </button>
            <button type="button" className="search-btn" onClick={() => setSearch(true)}>
              <Search size={17} strokeWidth={2} /><span>{t('search')}</span><kbd>/</kbd>
            </button>
          </div>
          <a className="brand" href="#" aria-label={t('frontPage')}><Logo /></a>
          <div className="top-r">
            <div className="hide-sm"><LanguageMenu /></div>
            <button type="button" className="ibtn only-sm" onClick={() => setSearch(true)} aria-label={t('search')}><Search size={18} /></button>
            <a className="ibtn hide-xs" href="#saved" aria-label={t('savedStories')}><Bookmark size={18} /><SavedCount /></a>
            <a className="btn-live" href={liveHref} onClick={e => goTo(liveHref, 'live', e)} aria-label={t('liveAria')}>{t('live')}</a>
          </div>
        </div>
      </header>
      <nav ref={navRef} className={`nav dk ${stuck ? 'stuck' : ''} ${reading ? 'reading' : ''}`} aria-label={t('sectionsNav')}>
        <div className="wrap nav-in">
          <a className="nav-mini" href="#" aria-label={t('frontPage')}><Logo /></a>
          <div className="nav-links" ref={linksRef}>
            {links.map(l => <a key={l.id} href={l.href} aria-current={current === l.id ? 'page' : undefined}>{l.name}</a>)}
          </div>
          <div className="nav-act">
            <button type="button" className="ibtn" onClick={() => setSearch(true)} aria-label={t('search')}><Search size={16} /></button>
            <LanguageMenu compact />
            <a className="ibtn" href="#saved" aria-label={t('savedStories')}><Bookmark size={16} /><SavedCount /></a>
          </div>
        </div>
        <span className="prog" aria-hidden="true" />
      </nav>
    </>
  )
}

/* ---------- full menu panel ---------- */
export function MenuPanel() {
  const { t } = useTranslation()
  const { sec, stories, lang, switchLang } = useContent()
  const open = useUI(s => s.menu)
  const setOpen = useUI(s => s.setMenu)
  const [focus, setFocus] = useState<string>('us')
  const close = () => setOpen(false)
  const list = (id: string) => (id === 'explainers' ? stories.filter(s => s.format === 'explainer') : stories.filter(s => s.section === id)).sort((a, b) => b.ts - a.ts)
  const shown = list(focus)
  const [lead, ...rest] = shown

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Portal>
        <Dialog.Overlay className="mp-overlay" />
        <Dialog.Content className="mp dk" aria-describedby={undefined} dir={lang.dir}>
          <div className="wrap mp-head">
            <a href="#" onClick={close} aria-label={t('frontPage')}><Logo /></a>
            <Dialog.Title className="sr">{t('menu')}</Dialog.Title>
            <Dialog.Close className="mp-close"><X size={18} /><span>{t('closeMenu')}</span></Dialog.Close>
          </div>
          <div className="wrap mp-body">
            <nav className="mp-list" aria-label={t('sectionsNav')}>
              {SECTION_IDS.map((id, i) => (
                <motion.a key={id} href={`#${id}`} onClick={close} onMouseEnter={() => setFocus(id)} onFocus={() => setFocus(id)}
                  className={focus === id ? 'on' : ''} initial={{ opacity: 0, x: lang.dir === 'rtl' ? 16 : -16 }} animate={{ opacity: 1, x: 0 }}
                  transition={{ delay: 0.04 * i, duration: 0.45, ease: [0.2, 0.7, 0.2, 1] }}>
                  <span>{sec(id).name}</span><small>{t('storyCount', { count: list(id).length })}</small>
                </motion.a>
              ))}
            </nav>
            <div className="mp-prev" aria-live="polite">
              <p className="mp-desc">{sec(focus).desc}</p>
              {lead && (
                <a className="mp-lead" href={storyHref(lead.id)} onClick={close}>
                  <span className="mp-img"><Img s={lead} sizes="420px" /></span>
                  <span className="mp-t">{lead.title}</span>
                </a>
              )}
              <ul>{rest.slice(0, 3).map(s => <li key={s.id}><a href={storyHref(s.id)} onClick={close}>{s.title}</a></li>)}</ul>
              <a className="mp-all" href={`#${focus}`} onClick={close}>{t('allSection', { name: sec(focus).name })}</a>
            </div>
          </div>
          <div className="wrap mp-foot">
            <div>
              <h2>{t('read')}</h2>
              <div className="mp-links">
                <a href="#" onClick={e => { goTo('#', 'today', e); close() }}>{t('todays7')}</a>
                <a href={liveHref} onClick={e => { goTo(liveHref, 'live', e); close() }}>{t('liveCoverage')}</a>
                <a href="#" onClick={e => { goTo('#', 'most-read', e); close() }}>{t('mostRead')}</a>
                <a href="#" onClick={e => { goTo('#', 'briefing', e); close() }}>{t('briefing')}</a>
                <a href="#saved" onClick={close}>{t('savedStories')}</a>
              </div>
            </div>
            <div>
              <h2>{t('languages')}</h2>
              <div className="mp-langs">
                {LANGS.map(l => (
                  <button key={l.code} type="button" className="chip" aria-pressed={lang.code === l.code} lang={l.code} onClick={() => switchLang(l.code)}>{l.name}</button>
                ))}
              </div>
            </div>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

/* ---------- search ---------- */
export function SearchDialog() {
  const { t } = useTranslation()
  const { stories, by, sec, author, lang } = useContent()
  const open = useUI(s => s.search)
  const setOpen = useUI(s => s.setSearch)
  const [q, setQ] = useState('')
  const [active, setActive] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)

  const v = q.trim().toLocaleLowerCase(lang.locale)
  const words = v.split(/\s+/).filter(Boolean)
  const hits = !v ? TICKER.map(id => by[id]).filter(Boolean)
    : stories.filter(s => {
        const hay = `${s.title} ${s.dek} ${author(s.author).name} ${sec(s.section).name} ${s.body.filter(b => typeof b === 'string').join(' ')}`.toLocaleLowerCase(lang.locale)
        return words.every(w => hay.includes(w))
      }).sort((a, b) => Number(b.title.toLocaleLowerCase(lang.locale).includes(v)) - Number(a.title.toLocaleLowerCase(lang.locale).includes(v)) || b.ts - a.ts).slice(0, 10)

  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (!hits.length) return
      const n = (active + (e.key === 'ArrowDown' ? 1 : -1) + hits.length) % hits.length
      setActive(n)
      listRef.current?.querySelectorAll('a')[n]?.scrollIntoView({ block: 'nearest' })
    } else if (e.key === 'Enter' && hits[active]) {
      e.preventDefault()
      location.hash = `story-${hits[active].id}`
      setOpen(false)
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={o => { setOpen(o); if (o) { setQ(''); setActive(0) } }}>
      <Dialog.Portal>
        <Dialog.Overlay className="sd-back" />
        <Dialog.Content className="sd-panel" aria-describedby={undefined} dir={lang.dir}>
          <Dialog.Title className="sr">{t('searchTitle')}</Dialog.Title>
          <div className="sd-field">
            <Search size={20} aria-hidden="true" />
            <input type="search" value={q} onChange={e => { setQ(e.target.value); setActive(0) }} onKeyDown={onKey}
              placeholder={t('searchPh')} autoComplete="off" aria-label={t('searchTitle')} autoFocus />
            <Dialog.Close className="sd-x">{t('esc')}</Dialog.Close>
          </div>
          <div className="sd-res" ref={listRef}>
            {hits.length ? <h2>{v ? t('results', { count: hits.length }) : t('trending')}</h2> : null}
            {hits.map((s, i) => (
              <a key={s.id} href={storyHref(s.id)} className={i === active ? 'on' : ''} onClick={() => setOpen(false)} onMouseEnter={() => setActive(i)}>
                <strong>{s.title}</strong><span className="sd-meta"><span>{sec(s.section).name}</span><span>{author(s.author).name}</span></span>
              </a>
            ))}
            {!hits.length && <p className="sd-none">{t('noResults', { q: q.trim() })}</p>}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

/* ---------- footer ---------- */
export function Footer() {
  const { t } = useTranslation()
  const { sec, lang, switchLang } = useContent()
  const setSearch = useUI(s => s.setSearch)
  return (
    <footer className="foot dk">
      <div className="wrap foot-top">
        <div className="foot-brand">
          <a href="#" aria-label={t('frontPage')}><Logo /></a>
          <p className="foot-tag">{t('tagline')}</p>
        </div>
        <div>
          <h2>{t('sectionsNav')}</h2>
          <ul>{SECTION_IDS.filter(id => id !== 'explainers').map(id => <li key={id}><a href={`#${id}`}>{sec(id).name}</a></li>)}</ul>
        </div>
        <div>
          <h2>{t('read')}</h2>
          <ul>
            <li><a href="#" onClick={e => goTo('#', 'today', e)}>{t('todays7')}</a></li>
            <li><a href={liveHref} onClick={e => goTo(liveHref, 'live', e)}>{t('liveCoverage')}</a></li>
            <li><a href="#explainers">{sec('explainers').name}</a></li>
            <li><a href="#" onClick={e => goTo('#', 'most-read', e)}>{t('mostRead')}</a></li>
            <li><a href="#" onClick={e => goTo('#', 'briefing', e)}>{t('briefing')}</a></li>
          </ul>
        </div>
        <div>
          <h2>{t('yourNews')}</h2>
          <ul>
            <li><a href="#">{t('home')}</a></li>
            <li><a href="#saved">{t('savedStories')}</a></li>
            <li><button type="button" onClick={() => setSearch(true)}>{t('search')}</button></li>
          </ul>
        </div>
        <div>
          <h2>{t('languages')}</h2>
          <ul className="foot-langs">
            {LANGS.map(l => <li key={l.code}><button type="button" lang={l.code} aria-pressed={lang.code === l.code} onClick={() => switchLang(l.code)}>{l.name}</button></li>)}
          </ul>
        </div>
      </div>
      <div className="wrap foot-bot">
        <p>{t('copyright')}</p>
        <button type="button" onClick={() => scrollTo({ top: 0, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })}>{t('backTop')}</button>
      </div>
    </footer>
  )
}
