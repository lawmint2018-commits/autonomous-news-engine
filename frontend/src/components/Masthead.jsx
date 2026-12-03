import { useState, useSyncExternalStore } from 'react';
import Logo, { Mark } from './Logo.jsx';
import { SearchIcon, BookmarkIcon, HomeIcon, GridIcon, CloseIcon } from './Icons.jsx';
import { SECTIONS, TOPICS } from '../data/sections.js';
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

// The menu bar: TWO rows, never wrapped (owner correction
// 2026-12-02 ~11:28 PKT — Phase 31 wrongly put everything on
// one line; the owner clearly ordered the war row on the second
// line). LINE 1 is the main menu — Home + every section (World,
// U.S., Politics, Business, Tech, AI, Science, Health, Sports,
// Culture, Opinion). LINE 2 is the war row — the "War &
// Conflicts" label + every war topic, in that order. Each row
// scrolls horizontally on narrow screens instead of wrapping
// (see .masthead-nav / .masthead-nav-war in app.css). Section
// and topic links are the real static page URLs (/world/,
// /topic/iran-vs-america/) — never hash anchors.
// Every section is linked, even one with no stories yet: its page
// now has an honest empty state (Section.jsx), so a missing section
// is a dead end in the navigation, not a page that must stay hidden.
// (The nav used to list only sections that already had stories, which
// hid World/U.S./Sports/Opinion from the menu while the homepage was
// already labelling stories with those sections.)
function SectionLinks({ route }) {
  const activeSection = route.name === 'section' ? route.id : route.name === 'story' ? route.section : null;
  return (
    <>
      <a href={to.home} aria-current={route.name === 'home' ? 'page' : undefined}>Home</a>
      {SECTIONS.map((s) => (
        <a key={s.id} href={to.section(s.id)} aria-current={activeSection === s.id ? 'page' : undefined}>{s.name}</a>
      ))}
    </>
  );
}

function WarLinks({ route }) {
  const activeTopic = route.name === 'topic' ? route.id : null;
  return (
    <>
      <span className="nav-row-label">War &amp; Conflicts</span>
      {TOPICS.map((t) => (
        <a key={t.id} href={to.topic(t.id)} aria-current={activeTopic === t.id ? 'page' : undefined}>{t.name}</a>
      ))}
    </>
  );
}

function shownSections(sections) {
  // All sections, always. The `sections` argument
  // (sections that currently have stories) is kept for the call
  // sites in App.jsx but no longer filters the menu.
  return SECTIONS;
}

function shownTopics(topics) {
  // All topics, always — a topic page with no stories yet has an
  // honest empty state (Topic.jsx), so there is no empty page to
  // hide from the menu.
  return TOPICS;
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
export function Masthead({ route, liveId, liveTitle, sections, topics }) {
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
        <p className="hide-sm">News from around the world, as it happens</p>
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
        <SectionLinks route={route} />
      </nav>
      <nav className="masthead-nav-war wrap" aria-label="War and conflicts">
        <WarLinks route={route} />
      </nav>
    </header>
  );
}

/** Compact bar: always on inner pages, slides in on the homepage once you scroll.
 * Two rows like the masthead (Phase 33): the owner ordered the war row on the
 * second line site-wide, and the old one combined row was the crammed menu in
 * his article-page screenshots. The bar is taller (~78px); the spacer below
 * matches it, and below 1100px the nav hides entirely (TabBar instead). */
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
          <div className="topbar-navs">
            <nav className="topbar-nav" aria-label="Sections">
              <SectionLinks route={route} />
            </nav>
            <nav className="topbar-nav-war" aria-label="War and conflicts">
              <WarLinks route={route} />
            </nav>
          </div>
          <Tools liveId={liveId} compact />
        </div>
      </header>
      {route.name !== 'home' && <div className="topbar-spacer" aria-hidden="true" />}
    </>
  );
}

/** App-style tab bar for phones. The fifth tab opens a sheet with every
 * populated section and war/conflict topic — the full menu, reachable
 * from any page. */
export function TabBar({ route, liveId, sections, topics }) {
  const { saved, setSearchOpen } = useApp();
  const [sheetOpen, setSheetOpen] = useState(false);
  const shown = shownSections(sections);
  const war = shownTopics(topics);
  return (
    <>
      <nav className="tabbar" aria-label="Quick navigation">
        <a href={to.home} aria-current={route.name === 'home' ? 'page' : undefined}>
          <HomeIcon />
          <span>Home</span>
        </a>
        {liveId && (
          <a
            href={to.story(liveId)}
            aria-current={route.name === 'story' && route.id === liveId ? 'page' : undefined}
            onClick={(e) => {
              // Tapping "Latest" while already reading the latest
              // story links to the same hash, so nothing happens.
              // Scroll to the top of the story instead — a visible
              // response, and the tab keeps its target.
              if (route.name === 'story' && route.id === liveId) {
                e.preventDefault();
                window.scrollTo({ top: 0, behavior: 'smooth' });
              }
            }}
          >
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
        <button type="button" onClick={() => setSheetOpen(true)} aria-expanded={sheetOpen} aria-controls="sections-sheet">
          <GridIcon />
          <span>Sections</span>
        </button>
      </nav>
      {sheetOpen && (
        <div className="sheet-backdrop" onClick={() => setSheetOpen(false)}>
          <div className="sheet" id="sections-sheet" role="dialog" aria-label="Sections" onClick={(e) => e.stopPropagation()}>
            <div className="sheet-head">
              <h2>Sections</h2>
              <button type="button" className="icon-btn" onClick={() => setSheetOpen(false)} aria-label="Close sections">
                <CloseIcon />
              </button>
            </div>
            <div className="sheet-list">
              {shown.map((s) => (
                <a key={s.id} href={to.section(s.id)} onClick={() => setSheetOpen(false)}>{s.name}</a>
              ))}
            </div>
            {war.length > 0 && (
              <>
                <h3 className="sheet-sub">War &amp; Conflicts</h3>
                <div className="sheet-list">
                  {war.map((t) => (
                    <a key={t.id} href={to.topic(t.id)} onClick={() => setSheetOpen(false)}>{t.name}</a>
                  ))}
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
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

export function Footer({ sections, topics }) {
  const { setSearchOpen } = useApp();
  const shown = shownSections(sections);
  const war = shownTopics(topics);
  return (
    <footer className="footer">
      <div className="wrap footer-grid">
        <div className="footer-about">
          <Mark size={44} />
          <p className="footer-tagline">News from around the world, as it happens. Seven stories to know, every morning.</p>
          <p className="footer-note">Every story on USNews7 is written by the USNews7 newsroom.</p>
        </div>
        <nav className="footer-col" aria-label="Sections">
          <h2>Sections</h2>
          {shown.map((s) => (
            <a key={s.id} href={to.section(s.id)}>{s.name}</a>
          ))}
        </nav>
        {war.length > 0 && (
          <nav className="footer-col" aria-label="War and conflicts">
            <h2>War &amp; Conflicts</h2>
            {war.map((t) => (
              <a key={t.id} href={to.topic(t.id)}>{t.name}</a>
            ))}
          </nav>
        )}
        <div className="footer-col">
          <h2>Your news</h2>
          <a href={to.home}>Home</a>
          <a href={to.saved}>Saved stories</a>
          <button type="button" className="linklike" onClick={() => setSearchOpen(true)}>Search</button>
          {/* Trust pages (design audit 2026-12-03, S-01): the
              pre-rendered homepage footer links these, but the SPA
              Footer did not — once the app mounted, every JS
              visitor lost the footer path to them. Plain URLs to
              the real static pages, mirroring _static_footer(). */}
          <a href="/about/">About USNews7</a>
          <a href="/newsroom/">Newsroom</a>
          <a href="/contact/">Contact</a>
          <a href="/corrections/">Corrections</a>
          <a href="/privacy/">Privacy</a>
        </div>
      </div>
      <div className="footer-giant wrap" aria-hidden="true">
        <span className="logo-us">US</span>
        <span className="logo-news">News</span>
        <Mark className="footer-giant-mark" />
      </div>
      <div className="wrap footer-base">
        <span>© 2026 USNews7.com</span>
        <span>Photos are credited to their photographers where a credit applies.</span>
      </div>
    </footer>
  );
}
