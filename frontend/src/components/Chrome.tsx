import { useDeferredValue, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { Dialog } from 'radix-ui'
import { motion } from 'motion/react'
import { Bookmark, Languages, Search, X } from 'lucide-react'
import { t } from '../i18n/en'
import { SECTION_IDS, useContent } from '../data/content'
import { TOPICS } from '../data/sections'
import type { LStory } from '../data/types'
import { currentLanguage, goLanguage, LANGUAGES } from '../lib/languages'
import { goTo, storyHref, to } from '../lib/router'
import { scoreStory } from '../lib/search'
import { useUI } from '../state/store'
import { Img, Logo, SavedCount } from './ui'

/* ---------- language switcher (owner order, Dec 5 ~10:47 PKT) ----------
 * A native <select> in the header (top row + sticky nav) offering
 * the top 30 languages. On change it navigates to Google
 * Translate's proxy for the current page (see lib/languages.ts for
 * why the proxy, not the dead Google widget or GTranslate free).
 * A native select is deliberate: it works on desktop and mobile,
 * is keyboard-accessible, and cannot clip or overlap anything. */
export function LanguageSelect({ className = '' }: { className?: string }) {
  return (
    <label className={`lang-select ${className}`.trim()} aria-label={t('language')}>
      <Languages size={16} aria-hidden="true" />
      <select
        aria-label={t('language')}
        value={currentLanguage()}
        onChange={e => goLanguage(e.target.value)}
      >
        {LANGUAGES.map(l => (
          <option key={l.code} value={l.code}>{l.native}</option>
        ))}
      </select>
    </label>
  )
}

/* ---------- header: masthead + sticky section bar ---------- */
export function Header({ current, reading }: { current: string; reading: boolean }) {
  const { sec, liveStory } = useContent()
  const setSearch = useUI(s => s.setSearch)
  const setMenu = useUI(s => s.setMenu)
  const mastRef = useRef<HTMLElement>(null)
  const navRef = useRef<HTMLElement>(null)
  const linksRef = useRef<HTMLDivElement>(null)
  const [stuck, setStuck] = useState(false)
  const liveHref = liveStory ? storyHref(liveStory) : '#'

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

  const links = [{ id: 'home', href: '#', name: t('home') }, ...SECTION_IDS.map(id => ({ id, href: to.section(id), name: sec(id).name }))]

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
            <button type="button" className="ibtn only-sm" onClick={() => setSearch(true)} aria-label={t('search')}><Search size={18} /></button>
            <a className="ibtn hide-xs" href="#saved" aria-label={t('savedStories')}><Bookmark size={18} /><SavedCount /></a>
            <LanguageSelect />
            <a className="btn-live" href={liveHref} onClick={e => goTo(liveHref, 'live', e)} aria-label={t('liveCoverage')}>{t('live')}</a>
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
            <LanguageSelect className="nav-lang" />
            <button type="button" className="ibtn" onClick={() => setSearch(true)} aria-label={t('search')}><Search size={16} /></button>
            <a className="ibtn" href="#saved" aria-label={t('savedStories')}><Bookmark size={16} /><SavedCount /></a>
          </div>
        </div>
        {/* Phase 8 (war nav, Dec 5, owner report): the homepage
            header was missing the War & Conflicts second line that
            every section page shows. The two-line menu is a keeper
            (line 1 sections, line 2 War & Conflicts with all 8
            topics) and must be the same on every page, so the SPA
            nav carries the war row too — same topics, same order,
            same styling as the static masthead/topbar. */}
        <div className="wrap nav-war">
          <span className="nav-war-label">{t('warConflicts')}</span>
          <div className="nav-war-links">
            {TOPICS.map(tp => <a key={tp.id} href={to.topic(tp.id)} aria-current={current === tp.id ? 'page' : undefined}>{tp.name}</a>)}
          </div>
        </div>
        <span className="prog" aria-hidden="true" />
      </nav>
    </>
  )
}

/* ---------- full menu panel ----------
 * Light overlay (plan §8, light-only law): white surface, dark text,
 * red accents — the demo's dark overlay is gone. Carries the full
 * two-row menu law: all 11 sections (row 1, with the hover preview)
 * and all 8 war topics (row 2, plain URLs, never wrapped). No
 * language chips, no "Most read" (fake reads are gone), no Briefing
 * shortcut (the newsletter is gone). */
export function MenuPanel() {
  const { sec, stories, liveStory } = useContent()
  const open = useUI(s => s.menu)
  const setOpen = useUI(s => s.setMenu)
  const [focus, setFocus] = useState<string>('us')
  const close = () => setOpen(false)
  const list = (id: string) => stories.filter(s => s.section === id).sort((a, b) => b.ts - a.ts)
  const shown = list(focus)
  const [lead, ...rest] = shown
  const liveHref = liveStory ? storyHref(liveStory) : '#'

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Portal>
        <Dialog.Overlay className="mp-overlay" />
        <Dialog.Content className="mp" aria-describedby={undefined}>
          <div className="wrap mp-head">
            <a href="#" onClick={close} aria-label={t('frontPage')}><Logo /></a>
            <Dialog.Title className="sr">{t('menu')}</Dialog.Title>
            <Dialog.Close className="mp-close"><X size={18} /><span>{t('closeMenu')}</span></Dialog.Close>
          </div>
          <div className="wrap mp-body">
            <nav className="mp-list" aria-label={t('sectionsNav')}>
              {SECTION_IDS.map((id, i) => (
                <motion.a key={id} href={to.section(id)} onClick={close} onMouseEnter={() => setFocus(id)} onFocus={() => setFocus(id)}
                  className={focus === id ? 'on' : ''} initial={{ opacity: 0, x: -16 }} animate={{ opacity: 1, x: 0 }}
                  transition={{ delay: 0.04 * i, duration: 0.45, ease: [0.2, 0.7, 0.2, 1] }}>
                  {/* Phase 8 (story counts, Dec 5, owner order): no
                      story count is shown anywhere — the count that
                      sat unevenly at the end of each row is gone. */}
                  <span>{sec(id).name}</span>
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
              <a className="mp-all" href={to.section(focus)} onClick={close}>{t('allSection', { name: sec(focus).name })}</a>
            </div>
          </div>
          <div className="wrap mp-topics">
            <h2>{t('warConflicts')}</h2>
            <nav className="mp-topic-links" aria-label={t('warConflicts')}>
              {TOPICS.map(tp => (
                <a key={tp.id} href={to.topic(tp.id)} onClick={close}>
                  {/* Phase 8 (story counts, Dec 5, owner order): no
                      story count is shown anywhere. */}
                  <span>{tp.name}</span>
                </a>
              ))}
            </nav>
          </div>
          <div className="wrap mp-foot">
            <div>
              <h2>{t('read')}</h2>
              <div className="mp-links">
                <a href="#" onClick={e => { goTo('#', 'today', e); close() }}>{t('todays7')}</a>
                <a href={liveHref} onClick={e => { goTo(liveHref, 'live', e); close() }}>{t('liveCoverage')}</a>
                <a href="#saved" onClick={close}>{t('savedStories')}</a>
              </div>
            </div>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

/* ---------- search ----------
 * The new SearchDialog chrome, with the current CommandPalette
 * scoring (plan §8): title +6, dek +3, section/author +4, body +1
 * per term — every term must hit somewhere — top 8 by score. The
 * empty-query view is the old go-to list: every section, Saved,
 * then the latest stories. Opens with `/` or Ctrl/Cmd+K (App.tsx).
 * Real data has no `format` field, so the +4 bucket is section +
 * author only. Body blocks are `string | {type:'h'|'quote', text}`. */
type SearchItem =
  | { kind: 'section' | 'topic' | 'saved'; id: string; href: string; label: string; hint: string }
  | { kind: 'story'; id: string; href: string; story: LStory }

export function SearchDialog() {
  const { stories, by, sec, author, latest } = useContent()
  const open = useUI(s => s.search)
  const setOpen = useUI(s => s.setSearch)
  const [q, setQ] = useState('')
  const deferred = useDeferredValue(q)
  const [active, setActive] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)

  const v = deferred.trim().toLocaleLowerCase()
  const terms = useMemo(() => v.split(/\s+/).filter(Boolean), [v])
  const items: SearchItem[] = useMemo(() => {
    if (!terms.length) {
      // Every section, then Saved, then the latest stories.
      return [
        ...SECTION_IDS.map((id): SearchItem => ({ kind: 'section', id, href: to.section(id), label: sec(id).name, hint: sec(id).desc })),
        { kind: 'saved', id: 'saved', href: to.saved, label: t('savedStories'), hint: t('savedEmptyDesc') },
        ...latest.slice(0, 4).map((id): SearchItem => ({ kind: 'story', id, href: storyHref(id), story: by[id] })),
      ]
    }
    return stories
      .map(s => ({ s, score: scoreStory(s, terms, sec(s.section).name, author(s.author).name) }))
      .filter(x => x.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 8)
      .map(({ s }): SearchItem => ({ kind: 'story', id: s.id, href: storyHref(s.id), story: s }))
  }, [terms, stories, by, sec, author, latest])

  useEffect(() => { setActive(0) }, [deferred])

  const go = (item: SearchItem) => {
    setOpen(false)
    // Section/topic links are plain URLs (full navigation); story and
    // saved are hash routes.
    if (item.kind === 'section' || item.kind === 'topic') location.href = item.href
    else location.hash = item.href.replace(/^#/, '')
  }

  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (!items.length) return
      const n = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
      setActive(n)
      listRef.current?.querySelectorAll('a')[n]?.scrollIntoView({ block: 'nearest' })
    } else if (e.key === 'Enter' && items[active]) {
      e.preventDefault()
      go(items[active])
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={o => { setOpen(o); if (o) { setQ(''); setActive(0) } }}>
      <Dialog.Portal>
        <Dialog.Overlay className="sd-back" />
        <Dialog.Content className="sd-panel" aria-describedby={undefined}>
          <Dialog.Title className="sr">{t('searchTitle')}</Dialog.Title>
          <div className="sd-field">
            <Search size={20} aria-hidden="true" />
            <input type="search" value={q} onChange={e => { setQ(e.target.value); setActive(0) }} onKeyDown={onKey}
              placeholder={t('searchPh')} autoComplete="off" aria-label={t('searchTitle')} autoFocus />
            <Dialog.Close className="sd-x">{t('esc')}</Dialog.Close>
          </div>
          <div className="sd-res" ref={listRef}>
            {items.length ? <h2>{v ? t('results') : t('goTo')}</h2> : null}
            {items.map((item, i) => (
              <a key={item.kind + item.id} href={item.href} className={i === active ? 'on' : ''} onClick={e => { e.preventDefault(); go(item) }} onMouseEnter={() => setActive(i)}>
                {item.kind === 'story' ? (
                  <><strong>{item.story.title}</strong><span className="sd-meta"><span>{sec(item.story.section).name}</span><span>{author(item.story.author).name}</span></span></>
                ) : (
                  <><strong>{item.label}</strong><span className="sd-meta"><span>{item.hint}</span></span></>
                )}
              </a>
            ))}
            {!items.length && <p className="sd-none">{t('noResults', { q: deferred.trim() })}</p>}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

/* ---------- footer ----------
 * Mirrors the static footer (build.py `_static_footer`) so Google
 * and no-JS readers see the same links: brand + tagline + note,
 * Sections, War & Conflicts, Your news with the six trust-page
 * links, and the honest photo-credit line in the base row. No
 * newsletter or language links anywhere; the Briefing link is gone
 * with the newsletter. */
export function Footer() {
  const { sec } = useContent()
  const setSearch = useUI(s => s.setSearch)
  return (
    <footer className="foot dk">
      <div className="wrap foot-top">
        <div className="foot-brand">
          <a href={to.home} aria-label={t('frontPage')}><Logo /></a>
          <p className="foot-tag">{t('tagline')}</p>
          <p className="foot-note">{t('footerNote')} Contact: <a href={`mai${'lto'}:${'lawmint2018'}@${'gmail.com'}`}>{'lawmint2018'}@{'gmail.com'}</a></p>
        </div>
        <div>
          <h2>{t('sectionsNav')}</h2>
          <ul>{SECTION_IDS.map(id => <li key={id}><a href={to.section(id)}>{sec(id).name}</a></li>)}</ul>
        </div>
        <div>
          <h2>{t('warConflicts')}</h2>
          <ul>{TOPICS.map(tp => <li key={tp.id}><a href={to.topic(tp.id)}>{tp.name}</a></li>)}</ul>
        </div>
        <div>
          <h2>{t('yourNews')}</h2>
          <ul>
            <li><a href={to.home}>{t('home')}</a></li>
            <li><a href={to.saved}>{t('savedStories')}</a></li>
            <li><button type="button" onClick={() => setSearch(true)}>{t('search')}</button></li>
            <li><a href="/about/">{t('aboutUs')}</a></li>
            <li><a href="/newsroom/">{t('newsroom')}</a></li>
            <li><a href="/editorial-policy/">{t('editorialPolicy')}</a></li>
            <li><a href="/author/nadeem/">Nadeem</a></li>
            <li><a href="/contact/">{t('contact')}</a></li>
            <li><a href="/corrections/">{t('corrections')}</a></li>
            <li><a href="/privacy/">{t('privacy')}</a></li>
          </ul>
        </div>
      </div>
      <div className="wrap foot-bot">
        <p>{t('copyright')} {t('photoCredit')}</p>
        <button type="button" onClick={() => scrollTo({ top: 0, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })}>{t('backTop')}</button>
      </div>
    </footer>
  )
}
