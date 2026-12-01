import { useMemo, useState } from 'react';
import WireRow from './WireRow.jsx';
import EmptyState from './EmptyState.jsx';

// "THE WIRE" river (§5.3): section filter chips + rows (12, then +6)
// + honest empty states. Owns chip + limit state; the rail Find query
// is passed in and combines with the chip filter.
const PAGE = 12;
const STEP = 6;

export default function WireRiver({ stories, sections, query, onClearQuery, now }) {
  const [filter, setFilter] = useState('all');
  const [limit, setLimit] = useState(PAGE);

  const q = (query || '').trim().toLowerCase();
  const filtered = useMemo(() => {
    let list = stories;
    if (filter !== 'all') list = list.filter((s) => s.section === filter);
    if (q) {
      list = list.filter((s) => `${s.title} ${s.dek || ''}`.toLowerCase().includes(q));
    }
    return list;
  }, [stories, filter, q]);

  const visible = filtered.slice(0, limit);
  const chips = [{ id: 'all', name: 'All' }, ...sections];

  return (
    <section className="wire" id="wire" aria-label="The Wire">
      <div className="wire-head">
        <h2>THE WIRE</h2>
        <span className="wire-fresh-note">FRESH IN THE LAST 5 HOURS</span>
      </div>
      <div className="chips" role="group" aria-label="Filter by section">
        {chips.map((c) => (
          <button
            key={c.id}
            type="button"
            className={`chip${filter === c.id ? ' is-active' : ''}`}
            aria-pressed={filter === c.id}
            onClick={() => {
              setFilter(c.id);
              setLimit(PAGE);
            }}
          >
            {c.name}
          </button>
        ))}
      </div>
      {q && (
        <p className="wire-match">
          {filtered.length} {filtered.length === 1 ? 'story' : 'stories'} matching &lsquo;{query.trim()}&rsquo;
          {' '}
          <button type="button" className="link-btn" onClick={onClearQuery}>Clear</button>
        </p>
      )}
      {filtered.length === 0 ? (
        <EmptyState
          label={q ? 'NOTHING MATCHES' : 'NOTHING FRESH'}
          text={
            q
              ? `Nothing matches '${query.trim()}' in the wire right now.`
              : 'No stories published in the last 5 hours. The latest major news is above; fresh stories will appear here as soon as they are published.'
          }
          action={
            q ? (
              <button type="button" className="btn-outline" onClick={onClearQuery}>
                Clear filters
              </button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div className="wire-rows">
            {visible.map((s) => (
              <WireRow key={s.id} story={s} now={now} />
            ))}
          </div>
          {filtered.length > visible.length && (
            <button type="button" className="show-more" onClick={() => setLimit((l) => l + STEP)}>
              Show 6 more stories
            </button>
          )}
        </>
      )}
    </section>
  );
}
