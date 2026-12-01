import { useEffect, useRef } from 'react';
import { to } from '../lib/router.js';
import { SECTIONS, TOPICS } from '../data/sections.js';
import { CloseIcon } from './Icons.jsx';
import { Wordmark } from './BrandBar.jsx';

// Full-screen mobile menu overlay (§4.3). Focus-trapped, Escape closes.
export default function MobileMenu({ data, route, open, onClose, fresh }) {
  const ref = useRef(null);
  const sectionCounts = {};
  const topicCounts = {};
  for (const s of data.latest) {
    sectionCounts[s.section] = (sectionCounts[s.section] || 0) + 1;
    for (const t of s.topics || []) topicCounts[t] = (topicCounts[t] || 0) + 1;
  }
  const sections = SECTIONS.filter((s) => sectionCounts[s.id] > 0);
  const topics = TOPICS.filter((t) => topicCounts[t.id] > 0);
  const activeSection = route.name === 'section' ? route.id : route.name === 'story' ? route.section : null;
  const activeTopic = route.name === 'topic' ? route.id : null;

  useEffect(() => {
    if (!open) return undefined;
    const el = ref.current;
    const prev = document.activeElement;
    const focusables = () => el.querySelectorAll('a[href], button');
    const first = focusables()[0];
    first && first.focus();
    document.body.style.overflow = 'hidden';
    const onKey = (e) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      } else if (e.key === 'Tab') {
        const items = [...focusables()];
        if (items.length === 0) return;
        const firstEl = items[0];
        const lastEl = items[items.length - 1];
        if (e.shiftKey && document.activeElement === firstEl) {
          e.preventDefault();
          lastEl.focus();
        } else if (!e.shiftKey && document.activeElement === lastEl) {
          e.preventDefault();
          firstEl.focus();
        }
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = '';
      if (prev && prev.focus) prev.focus();
    };
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="menu-overlay" role="dialog" aria-modal="true" aria-label="Sections" ref={ref}>
      <div className="menu-top">
        <Wordmark />
        <button type="button" className="menu-close" onClick={onClose} aria-label="Close menu">
          Close <CloseIcon />
        </button>
      </div>
      <div className="menu-body">
        <p className="menu-label">SECTIONS</p>
        <ul className="menu-list">
          {sections.map((s) => (
            <li key={s.id}>
              <a
                href={to.section(s.id)}
                onClick={onClose}
                className={activeSection === s.id ? 'is-active' : ''}
                aria-current={activeSection === s.id ? 'page' : undefined}
              >
                <span>{s.name}</span>
                <span className="menu-count">{sectionCounts[s.id]}</span>
              </a>
            </li>
          ))}
        </ul>
        {topics.length > 0 && (
          <>
            <p className="menu-label">CONFLICTS</p>
            <ul className="menu-list">
              {topics.map((t) => (
                <li key={t.id}>
                  <a
                    href={to.topic(t.id)}
                    onClick={onClose}
                    className={activeTopic === t.id ? 'is-active' : ''}
                    aria-current={activeTopic === t.id ? 'page' : undefined}
                  >
                    <span>{t.name}</span>
                    <span className="menu-count">{topicCounts[t.id]}</span>
                  </a>
                </li>
              ))}
            </ul>
          </>
        )}
        <ul className="menu-list menu-latest">
          <li>
            <a href={route.name === 'home' ? '#wire' : `${to.home}#wire`} onClick={onClose}>
              <span>
                <span className={`live-dot${fresh ? '' : ' is-grey'}`} aria-hidden="true" /> Latest
              </span>
            </a>
          </li>
        </ul>
      </div>
    </div>
  );
}
