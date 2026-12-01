import { useMemo, useState, useTransition } from 'react';
import { Briefing, OpinionBand } from '../components/Rail.jsx';
import { TodaysSeven, Explainers } from '../components/Bands.jsx';
import { RiverItem, SaveButton, SectionTag, StoryCard, StoryPhoto } from '../components/Stories.jsx';
import { HOMEPAGE_BLOCKS, SECTIONS, topicById } from '../data/sections.js';
import { to } from '../lib/router.js';
import { ago, clock } from '../lib/format.js';
import { useNow } from '../lib/useNow.js';

// The homepage is latest MAJOR news only — the owner's strict law
// (2026-11-30). "Major" is decided by the engine, not the frontend:
// each story in newsroom.json carries a `major` flag (a news section
// and not commerce — no deals/shopping/gift-guide pieces), and every
// homepage slot — Top story, Today's 7, Latest, and the section
// blocks — shows major stories only. Anything minor lives on its
// section page. A story from an older JSON without the flag counts
// as major, so a stale cache never empties the page. No invented
// labels, no fake "breaking" badges.
// Two different sources filing the same event produce near-identical
// headlines on the homepage ("UK annual house price growth flatlines
// in weakest performance…" beside "…stalls in November…", the same
// Beijing arrival twice). The backend dedup is the real fix; on the
// homepage we keep only the first of a near-duplicate pair so one
// event never appears twice on the page. A pair counts as the same
// event when the first five words of the normalised title match,
// after stripping a short leading "Source:" label ("Chinese State
// Media: Kim Jong Un…" and "Kim Jong-un arrives in Beijing…" share
// the key "kim jong un arrives in").
function dupKey(title) {
  let t = title.toLowerCase().replace(/['’]/g, '');
  const colon = t.indexOf(':');
  if (colon > 0 && colon <= 24) {
    const head = t.slice(0, colon).trim();
    if (head.split(' ').filter(Boolean).length <= 4) t = t.slice(colon + 1);
  }
  return t
    .replace(/[^a-z0-9 ]+/g, ' ')
    .split(' ')
    .filter(Boolean)
    .slice(0, 5)
    .join(' ');
}

function useFrontPage(data) {
  return useMemo(() => {
    const major = data.latest.filter((s) => s.major !== false);
    const lead = major[0] || null;
    const used = new Set(lead ? [lead.id] : []);
    const usedKeys = new Set(lead ? [dupKey(lead.title)] : []);
    const take = (list, n) => {
      const out = [];
      for (const s of list) {
        if (out.length >= n) break;
        if (used.has(s.id)) continue;
        const k = dupKey(s.title);
        if (usedKeys.has(k)) continue;
        used.add(s.id);
        usedKeys.add(k);
        out.push(s);
      }
      return out;
    };
    const seven = take(major, 7);
    // Section blocks: the freshest major stories in each block's
    // section (or, for War, in any war topic) not already on the
    // page above. Blocks share the exclusion set, so no story
    // appears twice on the homepage. Three stories per block: the
    // grid is three columns, and four stories wrapped a lone card
    // onto a second row leaving two blank slots (live screenshots:
    // Politics, World, Business and Sports all showed the gap).
    const blocks = HOMEPAGE_BLOCKS.map((block) => {
      const pool = block.kind === 'war'
        ? major.filter((s) => (s.topics || []).some((t) => block.topics.includes(t)))
        : major.filter((s) => s.section === block.id);
      return { ...block, stories: take(pool, 3) };
    });
    const shown = new Set([...used, ...seven.map((x) => x.id),
      ...blocks.flatMap((b) => b.stories.map((x) => x.id))]);
    return {
      lead,
      seven,
      blocks,
      // Opinion and explainers are their own labelled bands, not
      // news slots, so they draw from the full flow (opinion is
      // not a news section and never carries the major flag).
      opinion: data.latest.filter((s) => s.section === 'opinion' && !shown.has(s.id) && !usedKeys.has(dupKey(s.title))).slice(0, 3),
      explainers: data.latest.filter((s) => s.format === 'explainer' && !shown.has(s.id) && !usedKeys.has(dupKey(s.title))),
      feed: major.filter((s) => !shown.has(s.id) && !usedKeys.has(dupKey(s.title))),
      shown,
    };
  }, [data]);
}

// One homepage section block: up to four major stories in a grid,
// with a "See all" link to the section page (or, for War, chips
// linking to each war topic page). A block with no major stories
// stays hidden — never an empty block on the page.
function SectionBlock({ block }) {
  if (block.stories.length === 0) return null;
  return (
    <section className="more wrap" aria-label={block.name}>
      <div className="band-head">
        <h2>{block.name}</h2>
        {block.kind === 'section' && (
          <a className="link-arrow" href={to.section(block.id)}>See all {block.name}</a>
        )}
      </div>
      {block.kind === 'war' && (
        <div className="filters" role="group" aria-label="War topics">
          {block.topics.map((id) => (
            <a key={id} className="filter" href={to.topic(id)}>{topicById[id].name}</a>
          ))}
        </div>
      )}
      <div className={`more-grid${block.stories.length === 2 ? ' cols-2' : ''}`}>
        {block.stories.map((s) => (
          <StoryCard key={s.id} story={s} variant="card" />
        ))}
      </div>
    </section>
  );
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
  const { lead, seven, blocks, opinion, explainers, feed, shown } = useFrontPage(data);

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
      <title>USNews7 — News from around the world, as it happens</title>
      <Cover lead={lead} live={data.live} />
      <TodaysSeven stories={seven} />
      <div className="wrap split">
        <Latest stories={feed} shown={shown} sections={presentSections} />
        <aside className="rail">
          <Briefing stories={[lead, ...seven].slice(0, 7)} />
        </aside>
      </div>
      {blocks.map((block) => (
        <SectionBlock key={block.id} block={block} />
      ))}
      {opinion.length > 0 && <OpinionBand stories={opinion} />}
      {explainers.length > 0 && <Explainers stories={explainers} />}
    </>
  );
}
