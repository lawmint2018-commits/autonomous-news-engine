import { useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { SECTION_IDS, TOPIC_IDS } from '../data/sections.js';

/*
 * A tiny hash router built on useSyncExternalStore.
 * Routes are plain #names (e.g. #world, #story-water-accord, #saved) so they
 * survive any static host, including sandboxed previews.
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
  section: (id) => `#${id}`,
  topic: (id) => `#topic-${id}`,
  story: (id) => `#story-${id}`,
};

export function navigate(href) {
  const next = href.replace(/^#/, '');
  if (next === current) return;
  window.location.hash = next;
}
