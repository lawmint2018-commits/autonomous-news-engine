import { Activity, Component, Suspense, use, useEffect, useLayoutEffect, useState } from 'react';
import { AppProvider } from './lib/store.jsx';
import { getNewsroom, retryNewsroom, startLivePolling, onNewsroomUpdate } from './lib/api.js';
import { parseRoute, rememberedScroll, useHash, to } from './lib/router.js';
import { Masthead, TopBar, TabBar, Toasts, Footer } from './components/Masthead.jsx';
import CommandPalette from './components/CommandPalette.jsx';
import Home from './pages/Home.jsx';
import Article from './pages/Article.jsx';
import SectionPage from './pages/Section.jsx';
import TopicPage from './pages/Topic.jsx';
import Saved from './pages/Saved.jsx';
import { SECTIONS, TOPICS } from './data/sections.js';

class ErrorBoundary extends Component {
  state = { error: null };
  static getDerivedStateFromError(error) {
    return { error };
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="wrap empty" role="alert">
        <p className="empty-title">The news didn’t load</p>
        <p>Check your connection, then try again.</p>
        <button
          type="button"
          className="btn-primary"
          onClick={() => {
            retryNewsroom();
            this.setState({ error: null });
          }}
        >
          Try again
        </button>
      </div>
    );
  }
}

function Skeleton() {
  return (
    <div className="skeleton" aria-busy="true" aria-label="Loading USNews7">
      <div className="wrap sk-mast"><span className="sk sk-brand" /></div>
      <div className="wrap sk-hero">
        <span className="sk sk-art" />
        <span className="sk sk-rail" />
      </div>
      <div className="wrap sk-lines">
        <span className="sk" style={{ width: '72%' }} />
        <span className="sk" style={{ width: '54%' }} />
        <span className="sk" style={{ width: '38%' }} />
      </div>
    </div>
  );
}

function NotFound() {
  return (
    <div className="wrap empty">
      <p className="empty-title">That story isn’t here</p>
      <p>It may have been moved or the link may be incomplete.</p>
      <a className="btn-primary" href={to.home}>Go to the homepage</a>
    </div>
  );
}

function Site() {
  const data = use(getNewsroom());
  // Live polling (Phase 19): every 2 minutes the data layer checks
  // the live newsroom and swaps in fresh data when it changed; this
  // tick re-renders the site with it (the swapped promise is already
  // resolved, so `use()` above returns the new data without
  // re-suspending).
  const [, setLiveTick] = useState(0);
  useEffect(() => {
    const stop = startLivePolling();
    const off = onNewsroomUpdate(() => setLiveTick((t) => t + 1));
    return () => {
      off();
      stop();
    };
  }, []);
  const hash = useHash();
  const route = parseRoute(hash);
  const story = route.name === 'story' ? data.byId[route.id] : null;
  if (story) route.section = story.section;

  // The "latest" story is the freshest MAJOR article — the same story
  // the homepage cover leads with. data.latest[0] can be a minor piece
  // (a Cyber Monday deal), which used to make the TopBar / masthead
  // "Latest" link point at a deal while the cover showed something else.
  const lead = data.latest.find((s) => s.major !== false) || data.latest[0] || null;
  const leadId = lead ? lead.id : null;
  const liveTitle = lead ? lead.title : 'USNews7';
  const presentIds = new Set(data.latest.map((s) => s.section));
  const presentSections = SECTIONS.filter((s) => presentIds.has(s.id)).map((s) => s.id);
  const presentTopicIds = new Set(data.latest.flatMap((s) => s.topics || []));
  const presentTopics = TOPICS.filter((t) => presentTopicIds.has(t.id)).map((t) => t.id);

  useLayoutEffect(() => {
    window.scrollTo({ top: route.name === 'home' ? rememberedScroll('') : 0, behavior: 'instant' });
  }, [hash]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>
        Skip to content
      </a>
      {/* No "Latest" button while reading the latest story itself:
          it would link to the story already on screen, a dead tap.
          (Sibling desk's fix, re-applied after the shared-tree reset
          ~10:22 UTC. The mobile tab bar handles the same case by
          scrolling to the top instead — see TabBar in Masthead.jsx.) */}
      <TopBar route={route} liveId={route.name === 'story' && route.id === leadId ? null : leadId} sections={presentSections} />
      {route.name === 'home' && <Masthead route={route} liveId={leadId} liveTitle={liveTitle} sections={presentSections} topics={presentTopics} />}
      <main id="main" tabIndex={-1}>
        {/* React 19.2 Activity keeps the homepage mounted (live feed, filters, scroll) while you read. */}
        <Activity mode={route.name === 'home' ? 'visible' : 'hidden'}>
          <Home data={data} />
        </Activity>
        {route.name === 'story' && (story ? <Article key={story.id} story={story} data={data} /> : <NotFound />)}
        {route.name === 'section' && <SectionPage key={route.id} id={route.id} data={data} />}
        {route.name === 'topic' && <TopicPage key={route.id} id={route.id} data={data} />}
        {route.name === 'saved' && <Saved data={data} />}
      </main>
      <Footer sections={presentSections} topics={presentTopics} />
      <TabBar route={route} liveId={leadId} sections={presentSections} topics={presentTopics} />
      <CommandPalette data={data} />
      <Toasts />
    </>
  );
}

export default function App() {
  return (
    <AppProvider>
      <ErrorBoundary>
        <Suspense fallback={<Skeleton />}>
          <Site />
        </Suspense>
      </ErrorBoundary>
    </AppProvider>
  );
}
