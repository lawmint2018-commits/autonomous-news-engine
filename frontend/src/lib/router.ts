/*
 * A tiny hash router built on useSyncExternalStore.
 * Ported from the previous frontend (frontend/src/lib/router.js at
 * 20bd9dc) to TypeScript for the redesign — the demo's hash-only
 * router is NOT adopted.
 *
 * Story and saved routes are plain #names (e.g. #story-water-accord,
 * #saved) so they survive any static host, including sandboxed
 * previews. Section and topic links are NOT hash routes: they are
 * plain URLs (``/world/``, ``/topic/iran-vs-america/``) pointing at
 * the real static pages the site builder generates — the plain URLs
 * were 404s and Google refused to index them (2026-12-02), so the
 * menu links at the real pages. The hash spellings (#world,
 * #topic-iran-us) still parse, for direct links and legacy bookmarks.
 * Navigations run inside a View Transition when the browser supports it.
 */

import { useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import { SECTION_IDS, TOPIC_IDS, topicById } from '../data/sections'

export type Route =
  | { name: 'home' }
  | { name: 'story'; id: string }
  | { name: 'section'; id: string }
  | { name: 'topic'; id: string }
  | { name: 'saved' }

const listeners = new Set<() => void>()
const scrollMemory = new Map<string, number>()
let current = readHash()

function readHash(): string {
  try {
    return decodeURIComponent(window.location.hash.slice(1))
  } catch {
    return ''
  }
}

function reducedMotion(): boolean {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
}

function commit(): void {
  current = readHash()
  listeners.forEach((l) => l())
}

window.addEventListener('hashchange', () => {
  scrollMemory.set(current, window.scrollY)
  if (document.startViewTransition && !reducedMotion()) {
    document.startViewTransition(() => flushSync(commit))
  } else {
    commit()
  }
})

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useHash(): string {
  return useSyncExternalStore(subscribe, () => current, () => '')
}

export function parseRoute(hash: string): Route {
  if (!hash) return { name: 'home' }
  // Normalise the hash so every reasonable spelling of a route lands
  // on the same page instead of silently falling back to the
  // homepage: a leading slash (#/world), a "section/" prefix
  // (#section/world, #/section/world), a "story/" or "topic/" slash
  // form (#/story-<id> is canonical; #/story/<id> also works), and
  // #home. Anything still unrecognised is the homepage — there is no
  // separate 404 route in the SPA; unknown paths are handled by the
  // server-side _redirects (frontend/public/_redirects) and 404.html.
  let h = hash.replace(/^\/+/, '')
  if (h === '' || h === 'home') return { name: 'home' }
  if (h.startsWith('section/')) h = h.slice(8)
  if (h.startsWith('story/')) return { name: 'story', id: h.slice(6) }
  if (h.startsWith('topic/')) {
    const id = h.slice(6)
    if (TOPIC_IDS.includes(id)) return { name: 'topic', id }
    return { name: 'home' }
  }
  if (h.startsWith('story-')) return { name: 'story', id: h.slice(6) }
  if (h === 'saved') return { name: 'saved' }
  if (h.startsWith('topic-')) {
    const id = h.slice(6)
    if (TOPIC_IDS.includes(id)) return { name: 'topic', id }
    return { name: 'home' }
  }
  if (SECTION_IDS.includes(h)) return { name: 'section', id: h }
  return { name: 'home' }
}

/** Alias kept for the call sites that used the demo router's `parse`. */
export const parse = parseRoute

export function rememberedScroll(hash: string): number {
  return scrollMemory.get(hash) ?? 0
}

/** An element id to scroll to once the next route has rendered. */
export const pending = { target: null as string | null }

/** Follow a link that should land on a part of the destination page. */
export function goTo(href: string, target: string, e?: { preventDefault: () => void }): void {
  const here = href === '#' ? !location.hash || location.hash === '#' : location.hash === href
  const el = document.getElementById(target)
  if (here && el) {
    e?.preventDefault()
    el.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  } else {
    pending.target = target
  }
}

export const to = {
  home: '#',
  saved: '#saved',
  // Plain URLs to the real static pages: a section or topic link is a
  // full navigation to /world/ or /topic/<slug>/, never a hash anchor —
  // the static page is the indexable, canonical version.
  section: (id: string) => `/${id}/`,
  // A section pagination page (page 2+): the real static page
  // /<section>/page/2/.
  sectionPage: (id: string, page: number) => `/${id}/page/${page}/`,
  topic: (id: string) => `/topic/${topicById[id].slug}/`,
  story: (id: string) => `#story-${id}`,
}

export const storyHref = (id: string): string => `#story-${id}`

export function navigate(href: string): void {
  const next = href.replace(/^#/, '')
  if (next === current) return
  window.location.hash = next
}
