import { useOptimistic, useTransition } from 'react';
import Photo from './Photo.jsx';
import { BookmarkIcon } from './Icons.jsx';
import { sectionById } from '../data/sections.js';
import { to } from '../lib/router.js';
import { ago, clock } from '../lib/format.js';
import { useApp } from '../lib/store.jsx';
import { useNow } from '../lib/useNow.js';

export function SectionTag({ story, link = true }) {
  const s = sectionById[story.section];
  const label = story.format === 'explainer' ? `${s.name} explainer` : s.name;
  return link ? (
    <a className={`tag s-${s.id}`} href={to.section(s.id)}>{label}</a>
  ) : (
    <span className={`tag s-${s.id}`}>{label}</span>
  );
}

export function Meta({ story, author = true }) {
  const now = useNow();
  return (
    <p className="meta">
      {author && <span className="meta-author">{story.author.name}</span>}
      <time dateTime={story.published.toISOString()}>{ago(story.published, now)}</time>
      <span>{story.readMins} min read</span>
    </p>
  );
}

export function StoryPhoto({ story, className, priority, sizes }) {
  // Mode B stories whose feed supplied no image have no photo at
  // all — render nothing rather than a broken <img>. Callers that
  // lay out around the photo add `is-no-media` (see StoryCard /
  // RiverItem) so the empty slot collapses.
  if (!story.image) return null;
  return <Photo src={story.image} thumb={story.imageThumb} srcWidth={story.imageWidth} thumbWidth={story.thumbWidth} alt={story.imageAlt} className={className} priority={priority} sizes={sizes} />;
}

/** Save/unsave with an instant optimistic state while the write is in flight. */
export function SaveButton({ story, compact = false }) {
  const { saved, toggleSaved } = useApp();
  const isSaved = saved.includes(story.id);
  const [optimistic, setOptimistic] = useOptimistic(isSaved);
  const [, startTransition] = useTransition();

  function onClick(e) {
    e.preventDefault();
    e.stopPropagation();
    startTransition(async () => {
      setOptimistic(!isSaved);
      await toggleSaved(story.id);
    });
  }

  return (
    <button
      type="button"
      className={`btn-save ${compact ? 'is-compact' : ''}`}
      aria-pressed={optimistic}
      aria-label={compact ? (optimistic ? `Remove “${story.title}” from saved` : `Save “${story.title}”`) : undefined}
      onClick={onClick}
    >
      <BookmarkIcon filled={optimistic} />
      {!compact && <span>{optimistic ? 'Saved' : 'Save'}</span>}
    </button>
  );
}

/**
 * Story card. Variants:
 *  - "feature": large artwork, big serif headline and summary
 *  - "row": artwork beside the text
 *  - "card": artwork on top
 */
export function StoryCard({ story, variant = 'card', showDek = true, priority }) {
  const noMedia = !story.image;
  return (
    <article className={`story-card is-${variant} s-${story.section}${noMedia ? ' is-no-media' : ''}`}>
      <a className="card-link" href={to.story(story.id)} aria-label={story.title} />
      <div className="card-media">
        <StoryPhoto story={story} className="card-art" priority={priority} sizes={variant === 'feature' ? '(max-width: 760px) 100vw, 60vw' : '(max-width: 760px) 100vw, 30vw'} />
      </div>
      <div className="card-text">
        <SectionTag story={story} />
        <h3 className="card-title">{story.title}</h3>
        {showDek && <p className="card-dek">{story.dek}</p>}
        <div className="card-foot">
          <Meta story={story} author={variant !== 'row'} />
          <SaveButton story={story} compact />
        </div>
      </div>
    </article>
  );
}

/** Feed row: time in the margin, thumbnail at the end. */
export function RiverItem({ story }) {
  const now = useNow();
  const noMedia = !story.image;
  return (
    <article className={`river-item s-${story.section}${noMedia ? ' is-no-media' : ''}`}>
      <a className="card-link" href={to.story(story.id)} aria-label={story.title} />
      <div className="river-time">
        <time dateTime={story.published.toISOString()}>{clock(story.published)}</time>
        <span>{ago(story.published, now)}</span>
      </div>
      <div className="river-text">
        <SectionTag story={story} />
        <h3 className="river-title">{story.title}</h3>
        <p className="river-dek">{story.dek}</p>
        <div className="card-foot">
          <p className="meta">
            <span className="meta-author">{story.author.name}</span>
            <span>{story.readMins} min read</span>
          </p>
          <SaveButton story={story} compact />
        </div>
      </div>
      <div className="river-media">
        <StoryPhoto story={story} className="river-art" sizes="(max-width: 760px) 40vw, 240px" />
      </div>
    </article>
  );
}
