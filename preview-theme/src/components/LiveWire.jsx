import { clock } from '../lib/format.js';
import { to } from '../lib/router.js';

// Live-updates panel (§5.2). Used on the homepage and inline in live
// articles. Renders nothing when the list is empty.
export default function LiveWire({ live, limit = 5, storyId }) {
  let items = live || [];
  if (storyId) {
    const mine = items.filter((u) => u.story === storyId);
    if (mine.length > 0) items = mine;
  }
  items = items.slice(0, limit);
  if (items.length === 0) return null;
  return (
    <section className="live-wire" aria-label="Live updates">
      <p className="live-wire-head">
        <span className="live-dot" aria-hidden="true" /> LIVE UPDATES
      </p>
      <ul>
        {items.map((u, i) => (
          <li key={`${u.at?.getTime() || i}-${i}`} className={u.key ? 'is-key' : ''}>
            <span className="live-time">{u.at ? clock(u.at) : ''}</span>
            {u.story ? <a href={to.story(u.story)}>{u.text}</a> : <span>{u.text}</span>}
          </li>
        ))}
      </ul>
      <a className="live-wire-more" href={`${to.home}#wire`}>Follow the latest →</a>
    </section>
  );
}
