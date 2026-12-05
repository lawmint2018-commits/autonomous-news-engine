import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { ContentProvider } from './data/content'
import App from './App'

// Phase 8 (A6.1): the pre-rendered homepage inlines the static
// chrome CSS, whose bare `a{color:#e0182d}` is UNLAYERED — and
// unlayered beats the SPA's layered link colours, so every SPA
// link (nav, Live pill, buttons, LIVE tag) rendered red, including
// red-on-red on the Live pill. The static rule is scoped in
// build.py as `html:not(.spa-booted) a`, so mark the document the
// moment the SPA boots; the static pre-render keeps its red links
// until then, and static-only pages never get the class.
document.documentElement.classList.add('spa-booted')

// Phase 8 (A6.1, A6.8): the static chrome <style> also leaks
// other unlayered rules into the SPA — `.logo{color:#fff}` turns
// the menu wordmark white-on-white (invisible), and
// `.crumbs{justify-content:center}` centres the SPA's crumbs.
// The SPA has just replaced the static pre-render, so that <style>
// styles nothing any more; remove it before the first paint so
// the SPA's own @layer rules are the only ones in play. Identified
// by its distinctive masthead rule; a no-op when there is no
// pre-render (plain Vite shell).
for (const el of Array.from(document.querySelectorAll('style'))) {
  if (el.textContent?.includes('.masthead{background:#060d1c;}')) el.remove()
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ContentProvider>
      <App />
    </ContentProvider>
  </StrictMode>,
)
