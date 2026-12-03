import { useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { SECTION_IDS, TOPIC_IDS, topicById } from '../data/sections.js';

/*
 * A tiny hash router built on useSyncExternalStore.
 * Story and saved routes are plain #names (e.g. #story-water-accord,
 * #saved) so they survive any static host, including sandboxed
 * previews. Section and topic links are NOT hash routes: they are
 * plain URLs (``/world/``, ``/topic/iran-vs-america/``) pointing at
 * the real static pages the site builder generates (Phase 30, E6)
 * — the plain URLs were 404s and Google refused to index them
 * (2026-12-02), so the menu links at the real pages. The hash
 * spellings (#world, #topic-iran-us) still parse, for direct links
 * and legacy bookmarks.
 * Navigations run inside a View Transition when the browser supports it.
 */

const listeners = new Set();
const scrollMemory = new Map();
let current = readHash();

function readHash() {
  try {
    return decodeURIComponent(window.location.hash.slice(1));
  } catch {
    return '';
  }
}

function reducedMotion() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

function commit() {
  current = readHash();
  listeners.forEach((l) => l());
}

window.addEventListener('hashchange', () => {
  scrollMemory.set(current, window.scrollY);
  if (document.startViewTransition && !reducedMotion()) {
    document.startViewTransition(() => flushSync(commit));
  } else {
    commit();
  }
});

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useHash() {
  return useSyncExternalStore(subscribe, () => current, () => '');
}

export function parseRoute(hash) {
  if (!hash) return { name: 'home' };
  // Normalise the hash so every reasonable spelling of a route lands
  // on the same page instead of silently falling back to the
  // homepage: a leading slash (#/world), a "section/" prefix
  // (#section/world, #/section/world), a "story/" or "topic/" slash
  // form (#/story-<id> is canonical; #/story/<id> also works), and
  // #home. Anything still unrecognised is the homepage — there is no
  // separate 404 route in the SPA; unknown paths are handled by the
  // server-side _redirects (frontend/public/_redirects) and 404.html.
  let h = hash.replace(/^\/+/, '');
  if (h === '' || h === 'home') return { name: 'home' };
  if (h.startsWith('section/')) h = h.slice(8);
  if (h.startsWith('story/')) return { name: 'story', id: h.slice(6) };
  if (h.startsWith('topic/')) {
    const id = h.slice(6);
    if (TOPIC_IDS.includes(id)) return { name: 'topic', id };
    return { name: 'home' };
  }
  if (h.startsWith('story-')) return { name: 'story', id: h.slice(6) };
  if (h === 'saved') return { name: 'saved' };
  if (h.startsWith('topic-')) {
    const id = h.slice(6);
    if (TOPIC_IDS.includes(id)) return { name: 'topic', id };
    return { name: 'home' };
  }
  if (SECTION_IDS.includes(h)) return { name: 'section', id: h };
  return { name: 'home' };
}

export function rememberedScroll(hash) {
  return scrollMemory.get(hash) ?? 0;
}

export const to = {
  home: '#',
  saved: '#saved',
  // Plain URLs to the real static pages (Phase 30, E6): a section
  // or topic link is a full navigation to /world/ or
  // /topic/<slug>/, never a hash anchor — the static page is the
  // indexable, canonical version.
  section: (id) => `/${id}/`,
  // A section pagination page (page 2+): the real static page
  // /<section>/page/2/ (audit fix 2026-12-03, item 4 — the
  // pre-rendered article pages link "Older stories" here, and the
  // SPA mirrors it so client-side navigation matches).
  sectionPage: (id, page) => `/${id}/page/${page}/`,
  topic: (id) => `/topic/${topicById[id].slug}/`,
  story: (id) => `#story-${id}`,
};

export function navigate(href) {
  const next = href.replace(/^#/, '');
  if (next === current) return;
  window.location.hash = next;
}
