import { useEffect, useEffectEvent, useState } from 'react';
import { clock, ago } from '../lib/format.js';
import { to } from '../lib/router.js';
import { useNow } from '../lib/useNow.js';

/**
 * Live coverage. New posts queue up behind a "Show new updates" button instead of
 * shoving the list down while someone is reading it.
 * React 19.2: useEffectEvent lets the interval read fresh state without restarting.
 * The title is the story's own title — never a fixed sample headline.
 */
export default function LivePanel({ data, storyId, title, variant = 'rail' }) {
  const [entries, setEntries] = useState(data.live);
  const [pending, setPending] = useState([]);
  const [queueAt, setQueueAt] = useState(0);
  const now = useNow();
  const queued = data.liveQueued || [];

  const onTick = useEffectEvent(() => {
    if (queueAt >= queued.length) return;
    setPending((p) => [{ text: queued[queueAt], at: new Date(), fresh: true }, ...p]);
    setQueueAt(queueAt + 1);
  });

  useEffect(() => {
    const id = setInterval(onTick, 15_000);
    return () => clearInterval(id);
  }, []);

  function reveal() {
    setEntries((e) => [...pending, ...e.map((x) => ({ ...x, fresh: false }))]);
    setPending([]);
  }

  if (!entries.length && !pending.length) return null;

  const shown = variant === 'rail' ? entries.slice(0, 6) : entries;

  return (
    <section className={`live live-${variant}`} aria-label="Live coverage">
      <header className="live-head">
        <p className="live-flag">
          <i className="pulse" aria-hidden="true" />
          Live
        </p>
        <h2 className="live-title">{title}</h2>
        <p className="live-sub">Updated {ago(entries[0].at, now).toLowerCase()}</p>
      </header>
      {pending.length > 0 && (
        <button type="button" className="live-new" onClick={reveal}>
          Show {pending.length} new {pending.length === 1 ? 'update' : 'updates'}
        </button>
      )}
      <ol className="live-list">
        {shown.map((e) => (
          <li key={e.text} className={`${e.key ? 'is-key' : ''} ${e.fresh ? 'is-fresh' : ''}`}>
            <time dateTime={e.at.toISOString()}>{clock(e.at)}</time>
            <p>{e.story ? <a href={to.story(e.story)}>{e.text}</a> : e.text}</p>
          </li>
        ))}
      </ol>
      {variant === 'rail' && (
        <a className="live-more" href={to.story(storyId)}>
          Follow the full coverage
        </a>
      )}
    </section>
  );
}
