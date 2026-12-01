import { StoryCard, RiverItem } from '../components/Stories.jsx';
import { topicById, SECTIONS } from '../data/sections.js';
import { to } from '../lib/router.js';

// A war / conflict topic page: stories the classifier filed under this
// conflict (both sides named), in Latest order. A topic with no stories
// is never linked from the navigation; a direct visit shows this honest
// empty state instead of an empty page.
export default function TopicPage({ id, data }) {
  const topic = topicById[id];
  const all = data.latest.filter((s) => (s.topics || []).includes(id));
  const [first, second, ...rest] = all;
  const presentIds = new Set(data.latest.map((s) => s.section));

  if (!all.length) {
    return (
      <div className="wrap empty">
        <title>{`${topic.name} | USNews7`}</title>
        <p className="empty-title">No stories on {topic.name} yet</p>
        <p>Stories about this conflict will appear here as soon as they are collected, checked and published.</p>
        <a className="btn-primary" href={to.home}>Go to the homepage</a>
      </div>
    );
  }

  return (
    <div className={`section-page topic-page s-${id}`}>
      <title>{`${topic.name} | USNews7`}</title>
      <header className="section-head wrap">
        <div>
          <p className="eyebrow">War &amp; Conflicts</p>
          <h1 className="section-title">{topic.name}</h1>
        </div>
        <div className="section-aside">
          <p className="section-blurb">{topic.blurb}</p>
          <div className="section-controls">
            <p className="section-count">{all.length} {all.length === 1 ? 'story' : 'stories'}</p>
          </div>
        </div>
      </header>

      <div className="wrap section-grid">
        {first && <StoryCard story={first} variant="feature" priority />}
        {second && <StoryCard story={second} variant="card" />}
      </div>
      {rest.length > 0 && (
        <div className="wrap section-river">
          {rest.map((s) => (
            <RiverItem key={s.id} story={s} />
          ))}
        </div>
      )}

      <nav className="wrap elsewhere" aria-label="Other sections">
        <h2>More from USNews7</h2>
        <div className="filters">
          {SECTIONS.filter((s) => presentIds.has(s.id)).map((s) => (
            <a key={s.id} href={to.section(s.id)} className="filter">{s.name}</a>
          ))}
        </div>
      </nav>
    </div>
  );
}
