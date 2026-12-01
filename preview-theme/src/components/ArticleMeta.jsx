import { useEffect, useState } from 'react';
import { longDate } from '../lib/format.js';
import { useApp } from '../lib/store.jsx';
import { useSpeech, speechSupported } from '../lib/speech.js';
import { PlayIcon, PauseIcon, BookmarkIcon, LinkIcon } from './Icons.jsx';

export const SIZES = [
  { id: 'sm', label: 'A−', px: 17 },
  { id: 'md', label: 'A', px: 19 },
  { id: 'lg', label: 'A+', px: 22 },
];

export function readSize() {
  try {
    return localStorage.getItem('usnews7:size') || 'md';
  } catch {
    return 'md';
  }
}

function persistSize(id) {
  try {
    localStorage.setItem('usnews7:size', id);
  } catch {
    /* storage unavailable */
  }
}

// Sticky left meta column (§6.2): author, times, READ %, tools.
export default function ArticleMeta({ story, size, onSize, readPct, playing, onListen, saved, onSave, onCopy }) {
  const author = story.author || { name: 'USNews7 Newsroom', role: 'Newsroom' };
  return (
    <aside className="article-meta" aria-label="About this story">
      <div className="meta-block">
        <p className="meta-label">BY</p>
        <div className="meta-author">
          <span className="meta-monogram" aria-hidden="true">U7</span>
          <span>
            <span className="meta-name">{author.name}</span>
            <span className="meta-role">{(author.role || 'Newsroom').toUpperCase()}</span>
          </span>
        </div>
      </div>
      <div className="meta-block">
        <p className="meta-label">PUBLISHED</p>
        <p className="meta-time">{longDate(story.published)}</p>
        <p className="meta-label meta-label-gap">UPDATED</p>
        <p className="meta-time">{longDate(story.published)}</p>
      </div>
      <div className="meta-block">
        <p className="meta-label">READ</p>
        <p className="meta-read">READ {readPct}%</p>
        <div className="read-track" aria-hidden="true">
          <span style={{ width: `${readPct}%` }} />
        </div>
      </div>
      <div className="meta-tools" role="group" aria-label="Story tools">
        <button
          type="button"
          className={`tool-btn${playing ? ' is-on' : ''}`}
          onClick={onListen}
          disabled={!speechSupported}
          aria-label={playing ? 'Stop listening' : 'Listen to this story'}
        >
          {playing ? <PauseIcon /> : <PlayIcon />}
          <span>{playing ? 'Stop' : 'Listen'}</span>
        </button>
        <button
          type="button"
          className={`tool-btn${saved ? ' is-saved' : ''}`}
          onClick={onSave}
          aria-pressed={saved}
        >
          <BookmarkIcon filled={saved} />
          <span>{saved ? 'Saved' : 'Save'}</span>
        </button>
        <button type="button" className="tool-btn" onClick={onCopy}>
          <LinkIcon />
          <span>Copy link</span>
        </button>
        <div className="size-control" role="group" aria-label="Text size">
          {SIZES.map((s) => (
            <button
              key={s.id}
              type="button"
              className={size === s.id ? 'is-active' : ''}
              aria-pressed={size === s.id}
              aria-label={`Text size ${s.label}`}
              onClick={() => onSize(s.id)}
            >
              {s.label}
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
}

// Mobile inline tools row (§6.3): compact buttons + size control +
// author/times mono line. Rendered only <900px (CSS hides it above).
export function ArticleToolsMobile({ story, size, onSize, playing, onListen, saved, onSave, onCopy }) {
  return (
    <div className="article-tools-mobile">
      <div className="tools-row" role="group" aria-label="Story tools">
        <button
          type="button"
          className={`tool-btn${playing ? ' is-on' : ''}`}
          onClick={onListen}
          disabled={!speechSupported}
        >
          {playing ? <PauseIcon /> : <PlayIcon />}
          <span>{playing ? 'Stop' : 'Listen'}</span>
        </button>
        <button type="button" className={`tool-btn${saved ? ' is-saved' : ''}`} onClick={onSave} aria-pressed={saved}>
          <BookmarkIcon filled={saved} />
          <span>{saved ? 'Saved' : 'Save'}</span>
        </button>
        <button type="button" className="tool-btn" onClick={onCopy}>
          <LinkIcon />
          <span>Copy link</span>
        </button>
      </div>
      <div className="size-control" role="group" aria-label="Text size">
        {SIZES.map((s) => (
          <button
            key={s.id}
            type="button"
            className={size === s.id ? 'is-active' : ''}
            aria-pressed={size === s.id}
            aria-label={`Text size ${s.label}`}
            onClick={() => onSize(s.id)}
          >
            {s.label}
          </button>
        ))}
      </div>
      <p className="tools-meta">
        USNEWS7 NEWSROOM · {longDate(story.published)} · {story.readMins || 3} MIN READ
      </p>
    </div>
  );
}

export function useArticleTools(story) {
  const { saved, toggleSaved, toast } = useApp();
  const [size, setSize] = useState(readSize);
  const parts = [
    story.title,
    story.dek,
    ...(story.body || []).map((b) => (typeof b === 'string' ? b : b.text || '')),
  ].filter(Boolean);
  const { playing, play, stop } = useSpeech(parts);

  function onSize(id) {
    setSize(id);
    persistSize(id);
  }
  function onListen() {
    if (playing) stop();
    else play();
  }
  function onSave() {
    toggleSaved(story.id);
  }
  async function onCopy() {
    try {
      await navigator.clipboard.writeText(`https://usnews7.com/#story-${story.id}`);
      toast('Link copied');
    } catch {
      toast("Couldn't copy. The link is in your address bar.");
    }
  }
  return {
    size,
    onSize,
    playing,
    onListen,
    saved: saved.includes(story.id),
    onSave,
    onCopy,
    sizePx: (SIZES.find((s) => s.id === size) || SIZES[1]).px,
  };
}

// Reading position: % of the body element scrolled past.
export function useReadPct(bodyRef) {
  const [pct, setPct] = useState(0);
  useEffect(() => {
    let raf = 0;
    const update = () => {
      raf = 0;
      const el = bodyRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const total = r.height - window.innerHeight * 0.6;
      const p = Math.min(1, Math.max(0, -r.top / Math.max(1, total)));
      const pct = Math.round(p * 100);
      setPct(pct);
      // Report to the app shell for the mobile top bar's READ n% label.
      window.dispatchEvent(new CustomEvent('usnews7:read', { detail: pct }));
    };
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(update);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    update();
    return () => {
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
      cancelAnimationFrame(raf);
    };
  }, [bodyRef]);
  return pct;
}
