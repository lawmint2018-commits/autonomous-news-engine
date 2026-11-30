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
  if (hash.startsWith('story-')) return { name: 'story', id: hash.slice(6) };
  if (hash === 'saved') return { name: 'saved' };
  if (hash.startsWith('topic-')) {
    const id = hash.slice(6);
    if (TOPIC_IDS.includes(id)) return { name: 'topic', id };
    return { name: 'home' };
  }
  if (SECTION_IDS.includes(hash)) return { name: 'section', id: hash };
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
