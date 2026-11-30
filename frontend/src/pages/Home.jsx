import { useMemo, useState, useTransition } from 'react';
import { Briefing, OpinionBand } from '../components/Rail.jsx';
import { TodaysSeven, Explainers } from '../components/Bands.jsx';
import { RiverItem, SaveButton, SectionTag, StoryPhoto } from '../components/Stories.jsx';
import { SECTIONS } from '../data/sections.js';
import { to } from '../lib/router.js';
import { ago, clock } from '../lib/format.js';
import { useNow } from '../lib/useNow.js';

// The homepage is latest MAJOR news only — the strict law. "Major" is
// decided from real data already in the newsroom: every story here
// passed its mode's gate — Mode A the full-body (>= 200 words) +
// HD-image gate, Mode B headline + feed excerpt + link-out (with the
// feed's image where the feed supplied one, or none) — so the major
// stories are the freshest ones. Hero = the freshest story; the
// short list = the next freshest seven. No section is excluded from
// the pool and no minor story appears: everything else lives on the
// section pages. No invented labels, no fake "breaking" badges.
function useFrontPage(data) {
  return useMemo(() => {
    const lead = data.latest[0] || null;
    const used = new Set(lead ? [lead.id] : []);
    const take = (list, n) => {
      const out = [];
      for (const s of list) {
        if (out.length >= n) break;
        if (used.has(s.id)) continue;
        used.add(s.id);
        out.push(s);
      }
      return out;
    };
    const seven = take(data.latest, 7);
    const shown = new Set([...used, ...seven.map((x) => x.id)]);
    return {
      lead,
      seven,
      // Opinion and explainers get their own bands below, with only
      // the stories not already on the page above.
      opinion: data.latest.filter((s) => s.section === 'opinion' && !shown.has(s.id)).slice(0, 3),
      explainers: data.latest.filter((s) => s.format === 'explainer' && !shown.has(s.id)),
      feed: data.latest.filter((s) => !shown.has(s.id)),
      shown,
    };
  }, [data]);
}

function Cover({ lead, live }) {
  const now = useNow();
  return (
    <section className="cover wrap" aria-label="Top story">
      <article className={`cover-story${lead.image ? '' : ' is-no-media'}`}>
        <a className="cover-media" href={to.story(lead.id)} tabIndex={-1} aria-hidden="true">
          <StoryPhoto story={lead} className="cover-photo" priority sizes="(max-width: 760px) 100vw, 1320px" />
          <span className="cover-scrim" />
        </a>
        <div className="cover-overlay">
          <div className="cover-tags">
            <SectionTag story={lead} />
            {lead.live && <span className="chip-live"><i className="pulse pulse-white" aria-hidden="true" />Live coverage</span>}
          </div>
          <h1 className="cover-title">
            <a href={to.story(lead.id)}>{lead.title}</a>
          </h1>
        </div>
      </article>
      <div className="cover-below">
        <div className="cover-summary">
          <p className="cover-dek">{lead.dek}</p>
          <div className="cover-foot">
            <p className="meta">
              <span className="meta-author">By {lead.author.name}</span>
              <time dateTime={lead.published.toISOString()}>{ago(lead.published, now)}</time>
              <span>{lead.readMins} min read</span>
            </p>
            <div className="cover-actions">
              <a className="btn-primary" href={to.story(lead.id)}>Read the story</a>
              <SaveButton story={lead} />
            </div>
          </div>
        </div>
        <aside className="cover-live" aria-labelledby="cover-live-h">
          <p className="cover-live-flag" id="cover-live-h"><i className="pulse" aria-hidden="true" />Latest updates</p>
          <ol>
            {live.slice(0, 3).map((u) => (
              <li key={u.text}>
                <time dateTime={u.at.toISOString()}>{clock(u.at)}</time>
                <p>{u.story ? <a href={to.story(u.story)}>{u.text}</a> : u.text}</p>
              </li>
            ))}
          </ol>
          <a className="link-arrow" href={to.story(lead.id)}>Follow this story</a>
        </aside>
      </div>
    </section>
  );
}

/** Latest is fresh only, by the owner's rule: stories 1 minute to 5 hours
 * old. Anything older is not "latest" — it lives on its section page.
 * When nothing is that fresh, the empty state says so honestly instead
 * of dressing up stale stories as the latest. */
const FRESH_MIN_MS = 60 * 1000;
const FRESH_MAX_MS = 5 * 60 * 60 * 1000;

function Latest({ stories, shown, sections }) {
  const [filter, setFilter] = useState('all');
  const [limit, setLimit] = useState(6);
  const [isPending, startTransition] = useTransition();
  const now = useNow();
  const fresh = stories.filter((s) => {
    const age = now - s.published;
    return age >= FRESH_MIN_MS && age <= FRESH_MAX_MS;
  });
  // Only sections that actually have a fresh story get a filter.
  const freshSectionIds = new Set(fresh.map((s) => s.section));
  const filters = [{ id: 'all', name: 'All' }, ...sections.filter((s) => freshSectionIds.has(s.id))];
  // "All" skips what's already on the page above; a section filter shows everything in it.
  const list = filter === 'all' ? fresh.filter((s) => !shown.has(s.id)) : fresh.filter((s) => s.section === filter);
  const visible = list.slice(0, limit);

  return (
    <section className="latest" aria-labelledby="latest-h">
      <div className="band-head">
        <h2 id="latest-h">Latest</h2>
      </div>
      {fresh.length === 0 ? (
        <p className="empty-note">No stories published in the last 5 hours. The latest major news is above; fresh stories will appear here as soon as they are published.</p>
      ) : (
        <>
          <div className="filters" role="group" aria-label="Filter the latest stories">
            {filters.map((f) => (
              <button
                key={f.id}
                type="button"
                className="filter"
                aria-pressed={filter === f.id}
                onClick={() => startTransition(() => { setFilter(f.id); setLimit(6); })}
              >
                {f.name}
              </button>
            ))}
          </div>
          <div className={`river ${isPending ? 'is-pending' : ''}`}>
            {visible.map((s) => (
              <RiverItem key={s.id} story={s} />
            ))}
          </div>
          {list.length > limit && (
            <button type="button" className="btn-more" onClick={() => startTransition(() => setLimit((l) => l + 6))}>
              Show {Math.min(6, list.length - limit)} more {list.length - limit === 1 ? 'story' : 'stories'}
            </button>
          )}
        </>
      )}
    </section>
  );
}

export default function Home({ data }) {
  const { lead, seven, opinion, explainers, feed, shown } = useFrontPage(data);

  if (!lead) {
    return (
      <div className="wrap empty">
        <p className="empty-title">No stories yet</p>
        <p>New stories will appear here as soon as they are collected, checked and published.</p>
      </div>
    );
  }

  // Only sections that actually have stories get a filter.
  const presentIds = new Set(data.latest.map((s) => s.section));
  const presentSections = SECTIONS.filter((s) => presentIds.has(s.id));

  return (
    <>
      <title>USNews7 — America’s news, around the clock</title>
      <Cover lead={lead} live={data.live} />
      <TodaysSeven stories={seven} />
      <div className="wrap split">
        <Latest stories={feed} shown={shown} sections={presentSections} />
        <aside className="rail">
          <Briefing stories={[lead, ...seven].slice(0, 7)} />
        </aside>
      </div>
      {opinion.length > 0 && <OpinionBand stories={opinion} />}
      {explainers.length > 0 && <Explainers stories={explainers} />}
    </>
  );
}
