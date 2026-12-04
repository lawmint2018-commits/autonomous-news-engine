import { lazy, Suspense, useEffect, useLayoutEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { Direction } from 'radix-ui'
import { MotionConfig } from 'motion/react'
import { SECTION_IDS, sectionOf, useContent } from './data/content'
import { parse, pending, useHash } from './lib/router'
import { stopSpeech } from './lib/speech'
import { useUI } from './state/store'
import { Footer, Header, MenuPanel, SearchDialog } from './components/Chrome'
import { Toast } from './components/ui'
import Home from './pages/Home'

// Inner pages load as separate chunks.
const StoryPage = lazy(() => import('./pages/StoryPage'))
const SectionPage = lazy(() => import('./pages/SectionPage'))
const SavedPage = lazy(() => import('./pages/SavedPage'))

export default function App() {
  const { t } = useTranslation()
  const { lang } = useContent()
  const hash = useHash()
  const route = parse(hash, [...SECTION_IDS])
  const setSearch = useUI(s => s.setSearch)
  const positions = useRef(new Map<string, number>())
  const last = useRef<string | null>(null)
  const mainRef = useRef<HTMLElement>(null)

  // Remember where each view was scrolled, and land on a requested part of the next one.
  useLayoutEffect(() => {
    if (last.current !== null) positions.current.set(last.current, scrollY)
    last.current = hash
    stopSpeech()
    const restore = () => {
      const el = pending.target ? document.getElementById(pending.target) : null
      if (el) { el.scrollIntoView(); pending.target = null; return true }
      return false
    }
    if (!restore()) {
      scrollTo(0, positions.current.get(hash) ?? 0)
      if (pending.target) {
        // Lazy pages render a moment later; try once more after they arrive.
        const h = setTimeout(restore, 120)
        return () => clearTimeout(h)
      }
    }
  }, [hash])

  // "/" or Ctrl/Cmd+K opens search from anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement as HTMLElement | null
      const typing = !!el && (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable)
      if (!typing && (e.key === '/' || ((e.metaKey || e.ctrlKey) && e.key?.toLowerCase() === 'k'))) { e.preventDefault(); setSearch(true) }
    }
    addEventListener('keydown', onKey)
    return () => removeEventListener('keydown', onKey)
  }, [setSearch])

  const current = route.name === 'home' ? 'home' : route.name === 'section' ? route.id : route.name === 'story' ? (sectionOf(route.id) ?? '') : ''

  return (
    <Direction.Provider dir={lang.dir}>
      <MotionConfig reducedMotion="user">
        <button type="button" className="skip" onClick={() => { mainRef.current?.focus(); mainRef.current?.scrollIntoView() }}>{t('skip')}</button>
        <Header current={current} reading={route.name === 'story'} />
        <main id="app" ref={mainRef} tabIndex={-1}>
          <Suspense fallback={<div className="loading" aria-busy="true" />}>
            {route.name === 'home' && <Home />}
            {route.name === 'section' && <SectionPage id={route.id} />}
            {route.name === 'story' && <StoryPage key={route.id} id={route.id} />}
            {route.name === 'saved' && <SavedPage />}
          </Suspense>
        </main>
        <Footer />
        <MenuPanel />
        <SearchDialog />
        <Toast />
      </MotionConfig>
    </Direction.Provider>
  )
}
