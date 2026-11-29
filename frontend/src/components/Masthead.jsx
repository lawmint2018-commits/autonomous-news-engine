import { useSyncExternalStore } from 'react';
import Logo, { Mark } from './Logo.jsx';
import { SearchIcon, BookmarkIcon, HomeIcon } from './Icons.jsx';
import { SECTIONS } from '../data/sections.js';
import { to } from '../lib/router.js';
import { useApp } from '../lib/store.jsx';
import { longDate } from '../lib/format.js';

function useScrolledPast(px) {
  return useSyncExternalStore(
    (cb) => {
      window.addEventListener('scroll', cb, { passive: true });
      return () => window.removeEventListener('scroll', cb);
    },
    () => window.scrollY > px,
    () => false,
  );
}

function NavLinks({ route, sections }) {
  const active = route.name === 'section' ? route.id : route.name === 'story' ? route.section : null;
  // Only sections that actually have stories are linked; the rest stay
  // out of the navigation until the engine publishes into them.
  const shown = sections ? SECTIONS.filter((s) => sections.includes(s.id)) : SECTIONS;
  return (
    <>
      <a href={to.home} aria-current={route.name === 'home' ? 'page' : undefined}>Home</a>
      {shown.map((s) => (
        <a key={s.id} href={to.section(s.id)} aria-current={active === s.id ? 'page' : undefined}>{s.name}</a>
      ))}
    </>
  );
}

function Tools({ liveId, compact }) {
  const { saved, setSearchOpen } = useApp();
  return (
    <div className="tools-row">
      <button type="button" className="icon-btn" onClick={() => setSearchOpen(true)} aria-label="Search (Ctrl K)">
        <SearchIcon />
      </button>
      <a className="icon-btn hide-sm" href={to.saved} aria-label={`Saved stories${saved.length ? `, ${saved.length}` : ''}`}>
        <BookmarkIcon filled={saved.length > 0} />
        {saved.length > 0 && <span className="dot-count">{saved.length}</span>}
      </a>
      {liveId && (
        <a className={`btn-live ${compact ? 'is-compact' : ''}`} href={to.story(liveId)}>
          <i className="pulse pulse-white" aria-hidden="true" />
          Latest
        </a>
      )}
    </div>
  );
}

/** The big editorial masthead at the top of the homepage. */
export function Masthead({ route, liveId, liveTitle, sections }) {
  return (
    <header className="masthead">
      <div className="utility wrap">
        <p>{longDate()}</p>
        {liveId && (
          <a className="utility-live" href={to.story(liveId)}>
            <i className="pulse" aria-hidden="true" />
            <span>Latest: {liveTitle}</span>
          </a>
        )}
        <p className="hide-sm">America’s news, around the clock</p>
      </div>
      <div className="masthead-main wrap">
        <div className="masthead-side" />
        <a className="masthead-logo" href={to.home} aria-label="USNews7 home">
          <Logo size="xl" />
        </a>
        <div className="masthead-side is-end">
          <Tools liveId={liveId} />
        </div>
      </div>
      <nav className="masthead-nav wrap" aria-label="Sections">
        <NavLinks route={route} sections={sections} />
      </nav>
    </header>
  );
}

/** Compact bar: always on inner pages, slides in on the homepage once you scroll. */
export function TopBar({ route, liveId, sections }) {
  const scrolled = useScrolledPast(230);
  const shown = route.name !== 'home' || scrolled;
  return (
    <>
      <header className={`topbar ${shown ? 'is-shown' : ''}`} inert={!shown ? true : undefined}>
        <div className="topbar-inner wrap">
          <a className="topbar-logo" href={to.home} aria-label="USNews7 home">
            <Logo size="sm" />
          </a>
          <nav className="topbar-nav" aria-label="Sections">
            <NavLinks route={route} sections={sections} />
          </nav>
          <Tools liveId={liveId} compact />
        </div>
      </header>
      {route.name !== 'home' && <div className="topbar-spacer" aria-hidden="true" />}
    </>
  );
}

/** App-style tab bar for phones. */
export function TabBar({ route, liveId }) {
  const { saved, setSearchOpen } = useApp();
  return (
    <nav className="tabbar" aria-label="Quick navigation">
      <a href={to.home} aria-current={route.name === 'home' ? 'page' : undefined}>
        <HomeIcon />
        <span>Home</span>
      </a>
      {liveId && (
        <a href={to.story(liveId)} aria-current={route.name === 'story' && route.id === liveId ? 'page' : undefined}>
          <i className="pulse" aria-hidden="true" />
          <span>Latest</span>
        </a>
      )}
      <button type="button" onClick={() => setSearchOpen(true)}>
        <SearchIcon />
        <span>Search</span>
      </button>
      <a href={to.saved} aria-current={route.name === 'saved' ? 'page' : undefined}>
        <span className="tab-icon">
          <BookmarkIcon filled={saved.length > 0} />
          {saved.length > 0 && <span className="dot-count">{saved.length}</span>}
        </span>
        <span>Saved</span>
      </a>
    </nav>
  );
}

export function Toasts() {
  const { toasts } = useApp();
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className="toast">{t.message}</div>
      ))}
    </div>
  );
}

export function Footer({ sections }) {
  const { setSearchOpen } = useApp();
  const shown = sections ? SECTIONS.filter((s) => sections.includes(s.id)) : SECTIONS;
  return (
    <footer className="footer">
      <div className="wrap footer-grid">
        <div className="footer-about">
          <Mark size={44} />
          <p className="footer-tagline">America’s news, around the clock. Seven stories to know, every morning.</p>
          <p className="footer-note">USNews7 is independent news aggregation. Stories are written in USNews7’s own words from the facts, or republished in full where the licence allows. Original publishers are credited on every story.</p>
        </div>
        <nav className="footer-col" aria-label="Sections">
          <h2>Sections</h2>
          {shown.map((s) => (
            <a key={s.id} href={to.section(s.id)}>{s.name}</a>
          ))}
        </nav>
        <div className="footer-col">
          <h2>Your news</h2>
          <a href={to.home}>Home</a>
          <a href={to.saved}>Saved stories</a>
          <button type="button" className="linklike" onClick={() => setSearchOpen(true)}>Search</button>
        </div>
      </div>
      <div className="footer-giant wrap" aria-hidden="true">
        <span className="logo-us">US</span>
        <span className="logo-news">News</span>
        <Mark className="footer-giant-mark" />
      </div>
      <div className="wrap footer-base">
        <span>© 2026 USNews7.com</span>
        <span>Photos are stored locally and credited to their original publishers.</span>
      </div>
    </footer>
  );
}
