import { useEffect, useState } from 'react';
import { useNow } from '../lib/useNow.js';
import { to } from '../lib/router.js';
import { SECTIONS, sectionById } from '../data/sections.js';
import { Kicker } from '../components/LeadStory.jsx';
import StoryPhoto from '../components/StoryPhoto.jsx';
import WireRow from '../components/WireRow.jsx';
import EmptyState from '../components/EmptyState.jsx';

const PAGE = 12;
const STEP = 6;

// Section page (§7): giant name, blurb, real count, text lead, full
// wire river (all stories — no major filter, no freshness window),
// "MORE SECTIONS" text list.
export default function SectionPage({ id, data }) {
  const now = useNow();
  const [limit, setLimit] = useState(PAGE);
  const section = sectionById[id];
  const stories = data.latest.filter((s) => s.section === id);
  const lead = stories[0] || null;
  const rest = stories.slice(1, limit);
  const others = SECTIONS.filter(
    (s) => s.id !== id && data.latest.some((x) => x.section === s.id),
  );

  useEffect(() => {
    document.title = `${section ? section.name : id} | USNews7`;
  }, [id, section]);

  const countLabel = `${stories.length} ${stories.length === 1 ? 'STORY' : 'STORIES'}`;

  return (
    <div className="section-page">
      <header className="section-header">
        <p className="section-kicker">SECTION</p>
        <h1 className="section-name">{section ? section.name : id}</h1>
        {section && <p className="section-blurb">{section.blurb}</p>}
        <p className="section-count">{stories.length === 0 ? 'NOTHING HERE YET' : countLabel}</p>
        <hr className="rule-strong" />
      </header>

      {stories.length === 0 ? (
        <EmptyState
          label="NOTHING HERE YET"
          text={`No stories have been published in ${section ? section.name : id} yet. Fresh stories will appear here as soon as they are published.`}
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

      {others.length > 0 && (
        <section className="more-sections" aria-label="More sections">
          <h2>MORE SECTIONS</h2>
          <ul>
            {others.map((s) => {
              const n = data.latest.filter((x) => x.section === s.id).length;
              return (
                <li key={s.id}>
                  <a href={to.section(s.id)}>{s.name}</a>
                  <span className="more-sections-count">{n}</span>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
