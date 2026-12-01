import { useEffect, useState } from 'react';
import { useNow } from '../lib/useNow.js';
import { to } from '../lib/router.js';
import { TOPICS, topicById } from '../data/sections.js';
import { Kicker } from '../components/LeadStory.jsx';
import StoryPhoto from '../components/StoryPhoto.jsx';
import WireRow from '../components/WireRow.jsx';
import EmptyState from '../components/EmptyState.jsx';

const PAGE = 12;
const STEP = 6;

// Topic page (§7): same layout as Section, kicker "TOPIC — ONGOING
// COVERAGE", plus the "ALSO FOLLOWING" line linking the other topics.
export default function TopicPage({ id, data }) {
  const now = useNow();
  const [limit, setLimit] = useState(PAGE);
  const topic = topicById[id];
  const stories = data.latest.filter((s) => (s.topics || []).includes(id));
  const lead = stories[0] || null;
  const rest = stories.slice(1, limit);
  const others = TOPICS.filter((t) => t.id !== id);

  useEffect(() => {
    document.title = `${topic ? topic.name : id} | USNews7`;
  }, [id, topic]);

  return (
    <div className="section-page">
      <header className="section-header">
        <p className="section-kicker">TOPIC — ONGOING COVERAGE</p>
        <h1 className="section-name">{topic ? topic.name : id}</h1>
        {topic && <p className="section-blurb">{topic.blurb}</p>}
        <p className="section-count">
          {stories.length === 0
            ? 'NOTHING HERE YET'
            : `${stories.length} ${stories.length === 1 ? 'STORY' : 'STORIES'}`}
        </p>
        {others.length > 0 && (
          <p className="also-following">
            ALSO FOLLOWING:{' '}
            {others.map((t, i) => (
              <span key={t.id}>
                {i > 0 && ' · '}
                <a href={to.topic(t.id)}>{t.name.toUpperCase()}</a>
              </span>
            ))}
          </p>
        )}
        <hr className="rule-strong" />
      </header>

      {stories.length === 0 ? (
        <EmptyState
          label="NOTHING HERE YET"
          text={`No stories have been published on ${topic ? topic.name : id} yet. Fresh stories will appear here as soon as they are published.`}
          action={<a className="btn-outline" href={to.home}>Go to the homepage</a>}
        />
      ) : (
        <>
          <article className="section-lead" aria-label={lead.title}>
            <Kicker story={lead} now={now} />
            <h2 className="section-lead-h">
              <a href={to.story(lead.id)}>{lead.title}</a>
            </h2>
            {lead.dek && <p className="section-lead-dek">{lead.dek}</p>}
            {lead.image && (
              <figure className="section-lead-figure">
                <StoryPhoto story={lead} ratio="16/9" priority />
                {lead.imageAlt && lead.imageAlt !== lead.title && (
                  <figcaption>{lead.imageAlt}</figcaption>
                )}
              </figure>
            )}
            <hr className="rule-strong" />
          </article>
          <div className="wire-rows">
            {rest.map((s) => (
              <WireRow key={s.id} story={s} now={now} />
            ))}
          </div>
          {stories.length - 1 > rest.length && (
            <button type="button" className="show-more" onClick={() => setLimit((l) => l + STEP)}>
              Show 6 more stories
            </button>
          )}
        </>
      )}
    </div>
  );
}
