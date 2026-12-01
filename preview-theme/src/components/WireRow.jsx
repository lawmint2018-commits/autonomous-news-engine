import { ago, clock } from '../lib/format.js';
import { to } from '../lib/router.js';
import { sectionById } from '../data/sections.js';
import { ThumbPhoto } from './StoryPhoto.jsx';

// One wire row (§5.3): mono time + age, red section tag, headline,
// one-line dek, 96px square thumb (collapses when no thumb).
export default function WireRow({ story, now, showDek = true }) {
  const sec = sectionById[story.section];
  const thumb = story.imageThumb || story.image;
  return (
    <article className={`wire-row${thumb ? '' : ' no-thumb'}`}>
      <div className="wire-time">
        <span className="wire-clock">{clock(story.published)}</span>
        <span className="wire-age">{ago(story.published, now)}</span>
        <span className="wire-time-inline">
          {clock(story.published)} · {ago(story.published, now)} · {(sec ? sec.name : story.section).toUpperCase()}
        </span>
      </div>
      <div className="wire-main">
        <p className="wire-tag">
          {story.live && <span className="live-dot live-dot-sm" aria-hidden="true" />}
          <a href={to.section(story.section)}>{sec ? sec.name : story.section}</a>
        </p>
        <h3 className="wire-headline">
          <a href={to.story(story.id)}>{story.title}</a>
        </h3>
        {showDek && story.dek && <p className="wire-dek">{story.dek}</p>}
      </div>
      {thumb && (
        <a className="wire-thumb-link" href={to.story(story.id)} tabIndex={-1} aria-hidden="true">
          <ThumbPhoto story={story} />
        </a>
      )}
    </article>
  );
}
