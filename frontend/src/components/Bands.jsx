import { useRef, useState } from 'react';
import { Mark } from './Logo.jsx';
import { StoryPhoto, SectionTag } from './Stories.jsx';
import { Chevron } from './Icons.jsx';
import { to } from '../lib/router.js';
import { useNow } from '../lib/useNow.js';
import { ago } from '../lib/format.js';

/**
 * Today's 7: an index of the seven stories to know. Hover or focus a line and the
 * preview on the right swaps to that story's artwork.
 */
export function TodaysSeven({ stories }) {
  const [active, setActive] = useState(0);
  const now = useNow();
  const current = stories[active];
  if (!stories.length) return null;

  return (
    <section className="seven wrap" aria-labelledby="seven-h">
      <header className="seven-head">
        <h2 id="seven-h" className="seven-title">
          <span>Today’s</span>
          <Mark className="seven-mark" />
        </h2>
        <p className="seven-sub">The seven stories to know today, in the order we’d read them.</p>
      </header>
      <div className="seven-grid">
        <ol className="seven-list">
          {stories.map((s, i) => (
            <li key={s.id} className={i === active ? 'is-active' : ''}>
              <a
                href={to.story(s.id)}
                onMouseEnter={() => setActive(i)}
                onFocus={() => setActive(i)}
              >
                <span className="seven-n" aria-hidden="true">{i + 1}</span>
                <span className="seven-body">
                  <span className={`tag s-${s.section}`}>{s.section === 'us' ? 'U.S.' : s.section[0].toUpperCase() + s.section.slice(1)}</span>
                  <span className="seven-headline">{s.title}</span>
                  <span className="meta">
                    <time dateTime={s.published.toISOString()}>{ago(s.published, now)}</time>
                    <span>{s.readMins} min read</span>
                  </span>
                </span>
                <span className="seven-thumb">
                  <StoryPhoto story={s} className="seven-thumb-art" sizes="96px" />
                </span>
              </a>
            </li>
          ))}
        </ol>
        <div className="seven-preview" aria-hidden="true">
          <div className="seven-stage">
            {stories.map((s, i) => (
              <div key={s.id} className={`seven-frame ${i === active ? 'is-active' : ''}`}>
                <StoryPhoto story={s} className="seven-art" sizes="(max-width: 1100px) 50vw, 600px" />
              </div>
            ))}
            <span className="seven-badge">{active + 1}</span>
          </div>
          <p className="seven-caption">{current.dek}</p>
        </div>
      </div>
    </section>
  );
}

/** A native horizontal scroller with snap points, buttons and arrow keys. */
export function Explainers({ stories }) {
  const track = useRef(null);
  if (!stories.length) return null;
  function step(dir) {
    const el = track.current;
    if (!el) return;
    const item = el.firstElementChild;
    const w = item ? item.getBoundingClientRect().width + 24 : el.clientWidth * 0.8;
    el.scrollBy({ left: dir * w, behavior: 'smooth' });
  }
  return (
    <section className="explainers wrap" aria-labelledby="explainers-h">
      <div className="band-head">
        <div>
          <h2 id="explainers-h">Explainers</h2>
          <p className="band-sub">How things work, in a few clear steps.</p>
        </div>
        <div className="scroller-btns">
          <button type="button" onClick={() => step(-1)} aria-label="Previous explainers"><Chevron dir="left" /></button>
          <button type="button" onClick={() => step(1)} aria-label="Next explainers"><Chevron /></button>
        </div>
      </div>
      <div
        className="explainer-track"
        ref={track}
        tabIndex={0}
        aria-label="Explainers, scroll sideways"
        onKeyDown={(e) => {
          if (e.key === 'ArrowRight') { e.preventDefault(); step(1); }
          else if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1); }
        }}
      >
        {stories.map((s) => (
          <article key={s.id} className={`explainer s-${s.section}`}>
            <a className="card-link" href={to.story(s.id)} aria-label={s.title} />
            <div className="explainer-media">
              <StoryPhoto story={s} className="explainer-art" sizes="(max-width: 760px) 80vw, 320px" />
            </div>
            <SectionTag story={s} />
            <h3>{s.title}</h3>
            <p>{s.dek}</p>
          </article>
        ))}
      </div>
    </section>
  );
}
