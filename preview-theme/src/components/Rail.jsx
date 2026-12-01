import { clock, shortDate } from '../lib/format.js';
import { to } from '../lib/router.js';
import { SECTIONS, TOPICS } from '../data/sections.js';
import { SearchIcon } from './Icons.jsx';

// Desktop left rail (§4.2): clock, Find input, sections index with
// real counts, war topics with real counts, Latest row, rail footer.
export default function Rail({ data, route, query, onQuery, fresh }) {
  const now = new Date();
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

  return (
    <nav className="rail" aria-label="Sections">
      <div className="rail-clock">
        <div>{shortDate(now)}</div>
        <div>{clock(now)}</div>
      </div>
      <div className="rail-find">
        <SearchIcon />
        <label className="sr-only" htmlFor="rail-find">Find a story</label>
        <input
          id="rail-find"
          type="search"
          value={query}
          onChange={(e) => onQuery(e.target.value)}
          placeholder="Find a story…"
          autoComplete="off"
        />
      </div>
      <p className="rail-label">SECTIONS</p>
      <ul className="rail-list">
        {sections.map((s) => (
          <li key={s.id}>
            <a
              href={to.section(s.id)}
              className={activeSection === s.id ? 'is-active' : ''}
              aria-current={activeSection === s.id ? 'page' : undefined}
            >
              <span>{s.name}</span>
              <span className="rail-count">{sectionCounts[s.id]}</span>
            </a>
          </li>
        ))}
      </ul>
      {topics.length > 0 && (
        <>
          <p className="rail-label">CONFLICTS</p>
          <ul className="rail-list">
            {topics.map((t) => (
              <li key={t.id}>
                <a
                  href={to.topic(t.id)}
                  className={activeTopic === t.id ? 'is-active' : ''}
                  aria-current={activeTopic === t.id ? 'page' : undefined}
                >
                  <span>{t.name}</span>
                  <span className="rail-count">{topicCounts[t.id]}</span>
                </a>
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="rail-latest">
        <a href={route.name === 'home' ? '#wire' : `${to.home}#wire`}>
          <span className={`live-dot${fresh ? '' : ' is-grey'}`} aria-hidden="true" />
          Latest
        </a>
      </div>
      <div className="rail-footer">
        <p>USNews7 — America&apos;s news, around the clock.</p>
        <a href="#top" onClick={(e) => { e.preventDefault(); window.scrollTo({ top: 0, behavior: 'smooth' }); }}>
          Back to top ↑
        </a>
      </div>
    </nav>
  );
}
