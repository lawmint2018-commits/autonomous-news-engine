import { StoryCard, RiverItem } from '../components/Stories.jsx';
import { sectionById, SECTIONS } from '../data/sections.js';
import { to } from '../lib/router.js';

// Stories are always in Latest order. There is no "Most read" sort:
// the engine keeps no readership data and read counts are never invented.
export default function SectionPage({ id, data }) {
  const section = sectionById[id];
  const all = data.latest.filter((s) => s.section === id);
  const [first, second, ...rest] = all;
  const presentIds = new Set(data.latest.map((s) => s.section));

  return (
    <div className={`section-page s-${id}`}>
      <title>{`${section.name} news | USNews7`}</title>
      <header className="section-head wrap">
        <h1 className="section-title">{section.name}</h1>
        <div className="section-aside">
          <p className="section-blurb">{section.blurb}</p>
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
          {SECTIONS.filter((s) => s.id !== id && presentIds.has(s.id)).map((s) => (
            <a key={s.id} href={to.section(s.id)} className="filter">{s.name}</a>
          ))}
        </div>
      </nav>
    </div>
  );
}
