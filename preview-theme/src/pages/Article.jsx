import { useEffect, useRef } from 'react';
import { ago, longDate } from '../lib/format.js';
import { to } from '../lib/router.js';
import { useNow } from '../lib/useNow.js';
import { sectionById } from '../data/sections.js';
import { Kicker } from '../components/LeadStory.jsx';
import StoryPhoto from '../components/StoryPhoto.jsx';
import LiveWire from '../components/LiveWire.jsx';
import AtAGlance from '../components/AtAGlance.jsx';
import BodyBlock from '../components/BodyBlock.jsx';
import NextWire from '../components/NextWire.jsx';
import WireRow from '../components/WireRow.jsx';
import ArticleMeta, { ArticleToolsMobile, useArticleTools, useReadPct } from '../components/ArticleMeta.jsx';

// Article page (§6): "story file" — left-aligned header, sticky meta
// column beside a 640px sans body, full body text, no floating chrome.
export default function Article({ story, data }) {
  const now = useNow();
  const bodyRef = useRef(null);
  const readPct = useReadPct(bodyRef);
  const tools = useArticleTools(story);
  const sec = sectionById[story.section];

  useEffect(() => {
    document.title = `${story.title} | USNews7`;
    let meta = document.querySelector('meta[name="description"]');
    if (!meta) {
      meta = document.createElement('meta');
      meta.setAttribute('name', 'description');
      document.head.appendChild(meta);
    }
    meta.setAttribute('content', story.dek || story.title);
  }, [story]);

  const body = Array.isArray(story.body) ? story.body : [];
  // Inline live panel after the third body paragraph (§6.2).
  const liveAfter = Math.min(3, body.filter((b) => typeof b === 'string').length);
  let paraCount = 0;
  const bodyNodes = body.map((b, i) => {
    if (typeof b === 'string') paraCount += 1;
    const isInsertPoint = typeof b === 'string' && paraCount === liveAfter;
    return (
      <div key={i}>
        <BodyBlock block={b} />
        {isInsertPoint && story.live && <LiveWire live={data.live} storyId={story.id} />}
      </div>
    );
  });
  // Fewer than three paragraphs: live panel goes at the end.
  const liveAtEnd = story.live && paraCount < 3;

  // More in <Section>: same section first, fill from freshest others.
  const more = [];
  for (const s of data.latest) {
    if (more.length >= 3) break;
    if (s.id === story.id) continue;
    if (s.section === story.section) more.push(s);
  }
  if (more.length < 3) {
    for (const s of data.latest) {
      if (more.length >= 3) break;
      if (s.id === story.id || more.includes(s)) continue;
      more.push(s);
    }
  }
  // Next in the wire: next story in latest order, wraps to first.
  const idx = data.latest.findIndex((s) => s.id === story.id);
  const next = data.latest.length > 1 ? data.latest[(idx + 1) % data.latest.length] : null;

  return (
    <article className="article-page">
      <header className="article-header">
        <p className="breadcrumb">
          <a href={to.home}>HOME</a>
          <span aria-hidden="true"> / </span>
          <a href={to.section(story.section)}>{sec ? sec.name.toUpperCase() : story.section.toUpperCase()}</a>
        </p>
        <Kicker story={story} now={now} />
        <h1 className="article-h1">{story.title}</h1>
        {story.dek && <p className="article-dek">{story.dek}</p>}
        <p className="meta-line">
          USNEWS7 NEWSROOM · {longDate(story.published)} · UPDATED {ago(story.published, now)}
        </p>
        {story.image && (
          <figure className="article-figure">
            <StoryPhoto story={story} ratio="16/9" priority />
            {story.imageAlt && story.imageAlt !== story.title && (
              <figcaption>{story.imageAlt}</figcaption>
            )}
          </figure>
        )}
        <hr className="rule-strong" />
      </header>

      <ArticleToolsMobile story={story} {...tools} />

      <div className="article-layout">
        <ArticleMeta story={story} readPct={readPct} {...tools} />
        <div
          className="article-body"
          ref={bodyRef}
          style={{ fontSize: tools.sizePx, lineHeight: 1.75 }}
        >
          <AtAGlance summary={story.summary} dek={story.dek} />
          {bodyNodes}
          {liveAtEnd && <LiveWire live={data.live} storyId={story.id} />}
          <hr className="body-rule" />
          <p className="author-line">Written by the USNews7 newsroom.</p>
        </div>
      </div>

      {more.length > 0 && (
        <section className="more-section" aria-label={`More in ${sec ? sec.name : story.section}`}>
          <div className="more-head">
            <h2>MORE IN {(sec ? sec.name : story.section).toUpperCase()}</h2>
            <a className="mono-link" href={to.section(story.section)}>SEE ALL →</a>
          </div>
          <div className="more-rows">
            {more.map((s) => (
              <WireRow key={s.id} story={s} now={now} />
            ))}
          </div>
        </section>
      )}

      {next && next.id !== story.id && <NextWire story={next} />}
    </article>
  );
}
