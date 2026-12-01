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

/*
 * Plain-path deep links: the app is hash-routed, so a fresh load of
 * /world (no hash) used to land on the homepage — the server serves
 * index.html for every path, and the router only ever read the hash.
 * Cloudflare Pages _redirects cannot fix this: its rules never fire
 * for hash destinations (verified live 2026-12-01: /world, /saved,
 * /story/... and even /definitely-not-a-route all return 200 with no
 * redirect), so the app itself translates a known plain path into
 * its hash route on boot, before the first render. The hash wins when
 * one is already present, and unknown paths are left alone (the
 * router falls back to home). replaceState — not location.hash —
 * keeps this out of the history and leaves the address bar on the
 * canonical hash URL. Everything is guarded: a sandboxed preview or
 * odd host must never break the boot over routing.
 */
export function pathToHash(pathname) {
  const parts = (pathname || '').replace(/^\/+|\/+$/g, '').split('/').filter(Boolean);
  if (parts.length === 0) return '';
  const [first, second] = parts;
  const lower = first.toLowerCase();
  if (parts.length === 1) {
    if (SECTION_IDS.includes(lower)) return `#${lower}`;
    if (lower === 'saved') return '#saved';
    if (lower === 'home') return '#';
    return '';
  }
  if (parts.length === 2) {
    const id = second.toLowerCase();
    if (lower === 'section' && SECTION_IDS.includes(id)) return `#${id}`;
    if (lower === 'topic' && TOPIC_IDS.includes(id)) return `#topic-${id}`;
    // Canonical preview path, and the live site's legacy article path
    // (the preview has no static /article/ pages; a shared live-site
    // article link lands on the same story here). Slugs are kept
    // as-is — they are case-sensitive story ids.
    if (lower === 'story' || lower === 'article') return `#story-${second}`;
    if (lower === 'category' && SECTION_IDS.includes(id)) return `#${id}`;
  }
  return '';
}

function normalisePathToHash() {
  try {
    if (typeof window === 'undefined') return;
    if (window.location.hash) return; // hash wins
    const hash = pathToHash(window.location.pathname || '');
    if (!hash) return;
    const url = '/' + (window.location.search || '') + hash;
    if (window.history && typeof window.history.replaceState === 'function') {
      window.history.replaceState(null, '', url);
    } else {
      window.location.hash = hash;
    }
  } catch {
    // Never let routing break the boot.
  }
}

normalisePathToHash();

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
