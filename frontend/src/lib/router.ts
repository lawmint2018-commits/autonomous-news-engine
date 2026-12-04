import { useSyncExternalStore } from 'react'

/** Plain #name routing: #story-id, #section, #saved, or nothing for the front page. */
export type Route =
  | { name: 'home' }
  | { name: 'story'; id: string }
  | { name: 'section'; id: string }
  | { name: 'saved' }

const read = () => { try { return decodeURIComponent(location.hash.slice(1)) } catch { return '' } }
const subscribe = (cb: () => void) => { addEventListener('hashchange', cb); return () => removeEventListener('hashchange', cb) }

export function useHash() {
  return useSyncExternalStore(subscribe, read, () => '')
}

export function parse(hash: string, sections: string[]): Route {
  if (!hash) return { name: 'home' }
  if (hash.startsWith('story-')) return { name: 'story', id: hash.slice(6) }
  if (hash === 'saved') return { name: 'saved' }
  if (sections.includes(hash)) return { name: 'section', id: hash }
  return { name: 'home' }
}

/** An element id to scroll to once the next route has rendered. */
export const pending = { target: null as string | null }

/** Follow a link that should land on a part of the destination page. */
export function goTo(href: string, target: string, e?: { preventDefault: () => void }) {
  const here = href === '#' ? !location.hash || location.hash === '#' : location.hash === href
  const el = document.getElementById(target)
  if (here && el) {
    e?.preventDefault()
    el.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  } else {
    pending.target = target
  }
}

export const storyHref = (id: string) => `#story-${id}`
