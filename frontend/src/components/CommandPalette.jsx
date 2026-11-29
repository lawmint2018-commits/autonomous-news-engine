import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { SearchIcon, ReturnIcon } from './Icons.jsx';
import Photo from './Photo.jsx';
import { SECTIONS, sectionById } from '../data/sections.js';
import { navigate, to } from '../lib/router.js';
import { useApp } from '../lib/store.jsx';

function score(story, terms) {
  const title = story.title.toLowerCase();
  const dek = story.dek.toLowerCase();
  const extra = `${sectionById[story.section].name} ${story.author.name} ${story.format || ''}`.toLowerCase();
  const body = story.body.map((b) => (typeof b === 'string' ? b : b.text)).join(' ').toLowerCase();
  let s = 0;
  for (const t of terms) {
    const hit = (title.includes(t) ? 6 : 0) + (dek.includes(t) ? 3 : 0) + (extra.includes(t) ? 4 : 0) + (body.includes(t) ? 1 : 0);
    if (!hit) return 0;
    s += hit;
  }
  return s;
}

function Highlight({ text, terms }) {
  if (!terms.length) return text;
  const re = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi');
  return text.split(re).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part));
}

/** ⌘K search. Typing stays responsive because results render from a deferred query. */
export default function CommandPalette({ data }) {
  const { searchOpen, setSearchOpen } = useApp();

  useEffect(() => {
    function onKey(e) {
      const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '');
      if ((e.key === 'k' && (e.metaKey || e.ctrlKey)) || (e.key === '/' && !typing)) {
        e.preventDefault();
        setSearchOpen(true);
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [setSearchOpen]);

  if (!searchOpen) return null;
  return <Palette data={data} onClose={() => setSearchOpen(false)} />;
}

function Palette({ data, onClose }) {
  const [query, setQuery] = useState('');
  const deferred = useDeferredValue(query, '');
  const [active, setActive] = useState(0);
  const inputRef = useRef(null);
  const listRef = useRef(null);
  const returnFocus = useRef(document.activeElement);
  const stale = query !== deferred;

  const terms = useMemo(() => deferred.toLowerCase().split(/\s+/).filter(Boolean), [deferred]);

  const items = useMemo(() => {
    if (!terms.length) {
      // Sections that actually have stories, then the latest stories.
      const presentIds = new Set(data.latest.map((s) => s.section));
      return [
        ...SECTIONS.filter((s) => presentIds.has(s.id)).map((s) => ({ kind: 'section', id: s.id, href: to.section(s.id), label: s.name, hint: s.blurb })),
        { kind: 'saved', id: 'saved', href: to.saved, label: 'Saved stories', hint: 'Everything you’ve bookmarked' },
        ...data.latest.slice(0, 4).map((st) => ({ kind: 'story', id: st.id, href: to.story(st.id), story: st })),
      ];
    }
    return data.stories
      .map((st) => ({ st, s: score(st, terms) }))
      .filter((x) => x.s > 0)
      .sort((a, b) => b.s - a.s)
      .slice(0, 8)
      .map(({ st }) => ({ kind: 'story', id: st.id, href: to.story(st.id), story: st }));
  }, [terms, data]);

  useEffect(() => setActive(0), [deferred]);

  useEffect(() => {
    inputRef.current?.focus();
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const back = returnFocus.current;
    return () => {
      document.body.style.overflow = prev;
      back?.focus?.();
    };
  }, []);

  useEffect(() => {
    listRef.current?.querySelector('[data-active="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [active]);

  function go(item) {
    onClose();
    navigate(item.href);
  }

  function onKeyDown(e) {
    if (e.key === 'Escape') {
      e.preventDefault();
      onClose();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActive((a) => Math.min(items.length - 1, a + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((a) => Math.max(0, a - 1));
    } else if (e.key === 'Enter' && items[active]) {
      e.preventDefault();
      go(items[active]);
    } else if (e.key === 'Tab') {
      e.preventDefault();
    }
  }

  const sectionItems = items.filter((i) => i.kind !== 'story');
  const storyItems = items.filter((i) => i.kind === 'story');
  let n = -1;

  const renderItem = (item) => {
    n += 1;
    const idx = n;
    const isActive = idx === active;
    return (
      <li key={item.kind + item.id} role="option" aria-selected={isActive} data-active={isActive} id={`pal-${idx}`}>
        <a
          href={item.href}
          onClick={(e) => {
            e.preventDefault();
            go(item);
          }}
          onMouseMove={() => setActive(idx)}
          className={item.kind === 'story' ? 'pal-story' : 'pal-section'}
        >
          {item.kind === 'story' ? (
            <>
              <Photo src={item.story.image} thumb={item.story.imageThumb} srcWidth={item.story.imageWidth} thumbWidth={item.story.thumbWidth} alt={item.story.imageAlt} className="pal-art" sizes="80px" />
              <span className="pal-text">
                <span className={`tag s-${item.story.section}`}>{sectionById[item.story.section].name}</span>
                <span className="pal-title"><Highlight text={item.story.title} terms={terms} /></span>
              </span>
            </>
          ) : (
            <span className="pal-text">
              <span className={`pal-title s-${item.id}`}>{item.label}</span>
              <span className="pal-hint">{item.hint}</span>
            </span>
          )}
          {isActive && <ReturnIcon className="pal-enter" />}
        </a>
      </li>
    );
  };

  return (
    <div className="palette-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Search USNews7" onKeyDown={onKeyDown}>
        <div className="palette-input">
          <SearchIcon />
          <input
            ref={inputRef}
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search stories, sections and writers"
            aria-label="Search"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-activedescendant={items.length ? `pal-${active}` : undefined}
            autoComplete="off"
            spellCheck="false"
          />
          <button type="button" className="palette-esc" onClick={onClose}>Esc</button>
        </div>
        <div className={`palette-body ${stale ? 'is-stale' : ''}`} ref={listRef}>
          {items.length === 0 ? (
            <div className="palette-empty">
              <p>No stories match “{deferred}”.</p>
              <p>Try a broader word, a section like Climate, or a writer’s name.</p>
            </div>
          ) : (
            <ul id="palette-list" role="listbox" aria-label="Results">
              {sectionItems.length > 0 && <li className="pal-group" role="presentation">Go to</li>}
              {sectionItems.map(renderItem)}
              {storyItems.length > 0 && (
                <li className="pal-group" role="presentation">{terms.length ? `${storyItems.length} matching ${storyItems.length === 1 ? 'story' : 'stories'}` : 'Latest'}</li>
              )}
              {storyItems.map(renderItem)}
            </ul>
          )}
        </div>
        <div className="palette-foot">
          <span><kbd>↑</kbd><kbd>↓</kbd> to move</span>
          <span><kbd>Enter</kbd> to open</span>
          <span><kbd>Esc</kbd> to close</span>
        </div>
      </div>
    </div>
  );
}
