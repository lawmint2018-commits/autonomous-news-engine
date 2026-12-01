import { ago, clock, longDate } from '../lib/format.js';
import { to } from '../lib/router.js';
import { sectionById } from '../data/sections.js';
import StoryPhoto from './StoryPhoto.jsx';

// Kicker shared by the lead and article headers: red section tag,
// relative time, read minutes; red LIVE marker first when live.
export function Kicker({ story, now }) {
  const sec = sectionById[story.section];
  return (
    <p className="kicker">
      {story.live && (
        <span className="kicker-live">
          <span className="live-dot" aria-hidden="true" /> LIVE
        </span>
      )}
      <a className="kicker-section" href={to.section(story.section)}>
        {sec ? sec.name : story.section}
      </a>
      <span aria-hidden="true"> · </span>
      <span>{ago(story.published, now)}</span>
      <span aria-hidden="true"> · </span>
      <span>{story.readMins || 3} MIN READ</span>
    </p>
  );
}

// Lead story (§5.1): giant grotesque headline, dek, meta line,
// photo BELOW the text, 2px closing rule.
export default function LeadStory({ story, now }) {
  return (
    <article className="lead" aria-label={story.title}>
      <Kicker story={story} now={now} />
      <h1 className="lead-h1">
        <a href={to.story(story.id)}>{story.title}</a>
      </h1>
      {story.dek && <p className="lead-dek">{story.dek}</p>}
      <p className="meta-line">
        USNEWS7 NEWSROOM · {longDate(story.published)} · {story.readMins || 3} MIN READ
      </p>
      {story.image && (
        <figure className="lead-figure">
          <StoryPhoto story={story} ratio="16/9" priority />
          {story.imageAlt && story.imageAlt !== story.title && (
            <figcaption>{story.imageAlt}</figcaption>
          )}
        </figure>
      )}
      <hr className="rule-strong" />
    </article>
  );
}
