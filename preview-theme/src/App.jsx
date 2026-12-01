import { Component, Suspense, use, useEffect, useLayoutEffect, useState } from 'react';
import { AppProvider, useApp } from './lib/store.jsx';
import { getNewsroom, retryNewsroom, startLivePolling, onNewsroomUpdate } from './lib/api.js';
import { parseRoute, rememberedScroll, useHash, to } from './lib/router.js';
import { useNow } from './lib/useNow.js';
import BrandBar from './components/BrandBar.jsx';
import Ticker from './components/Ticker.jsx';
import Rail from './components/Rail.jsx';
import MobileMenu from './components/MobileMenu.jsx';
import Footer from './components/Footer.jsx';
import Skeleton from './components/Skeleton.jsx';
import EmptyState from './components/EmptyState.jsx';
import Home from './pages/Home.jsx';
import Article from './pages/Article.jsx';
import SectionPage from './pages/Section.jsx';
import TopicPage from './pages/Topic.jsx';
import { SECTIONS, TOPICS } from './data/sections.js';

class ErrorBoundary extends Component {
  state = { error: null };
  static getDerivedStateFromError(error) {
    return { error };
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="content-narrow empty" role="alert">
        <p className="empty-label">THE WIRE DIDN&apos;T LOAD</p>
        <p>Check your connection, then try again.</p>
        <button
          type="button"
          className="btn-outline"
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

function NotFound() {
  return (
    <div className="content-narrow">
      <EmptyState
        label="NOTHING HERE YET"
        text="That story isn't here. It may have been moved or the link may be incomplete."
        action={<a className="btn-outline" href={to.home}>Go to the homepage</a>}
      />
    </div>
  );
}

function Toasts() {
  const { toasts } = useApp();
  return (
    <div className="toasts" aria-live="polite" aria-atomic="false">
      {toasts.map((t) => (
        <div className="toast" key={t.id} role="status">{t.message}</div>
      ))}
    </div>
  );
}

function Site() {
  const data = use(getNewsroom());
  const [, setLiveTick] = useState(0);
  const [menuOpen, setMenuOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [readPct, setReadPct] = useState(null);
  const now = useNow();

  useEffect(() => {
    const stop = startLivePolling();
    const off = onNewsroomUpdate(() => setLiveTick((t) => t + 1));
    return () => {
      off();
      stop();
    };
  }, []);

  // Reading position reported by the article page (for the mobile
  // top bar's READ n% label); cleared when leaving an article.
  useEffect(() => {
    const onRead = (e) => setReadPct(e.detail);
    window.addEventListener('usnews7:read', onRead);
    return () => window.removeEventListener('usnews7:read', onRead);
  }, []);

  const hash = useHash();
  const route = parseRoute(hash);
  // No Saved page in this theme: #saved falls back to home.
  if (route.name === 'saved') route.name = 'home';
  const story = route.name === 'story' ? data.byId[route.id] : null;
  if (story) route.section = story.section;

  const presentIds = new Set(data.latest.map((s) => s.section));
  const presentSections = SECTIONS.filter((s) => presentIds.has(s.id));
  const presentTopicIds = new Set(data.latest.flatMap((s) => s.topics || []));
  const presentTopics = TOPICS.filter((t) => presentTopicIds.has(t.id));

  const newest = data.latest[0];
  const fresh = newest ? Date.now() - newest.published.getTime() <= 5 * 60 * 60 * 1000 : false;

  useLayoutEffect(() => {
    window.scrollTo({ top: route.name === 'home' ? rememberedScroll('') : 0, behavior: 'instant' });
    setMenuOpen(false);
    if (route.name !== 'story') setReadPct(null);
  }, [hash]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>
        Skip to content
      </a>
      <BrandBar now={now} onOpenMenu={() => setMenuOpen(true)} menuOpen={menuOpen} route={route} readPct={route.name === 'story' ? readPct : null} />
      <Ticker ticker={data.ticker} updatedAt={newest ? newest.published : null} />
      <div className="shell" id="top">
        <Rail data={data} route={route} query={query} onQuery={setQuery} fresh={fresh} />
        <main id="main" className="content" tabIndex={-1}>
          {route.name === 'home' && <Home data={data} query={query} onClearQuery={() => setQuery('')} />}
          {route.name === 'story' && (story ? <Article key={story.id} story={story} data={data} /> : <NotFound />)}
          {route.name === 'section' && <SectionPage key={route.id} id={route.id} data={data} />}
          {route.name === 'topic' && <TopicPage key={route.id} id={route.id} data={data} />}
        </main>
      </div>
      <Footer sections={presentSections} topics={presentTopics} />
      <MobileMenu data={data} route={route} open={menuOpen} onClose={() => setMenuOpen(false)} fresh={fresh} />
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
