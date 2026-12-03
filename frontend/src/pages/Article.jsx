import { useEffect, useRef, useState } from 'react';
import LivePanel from '../components/LivePanel.jsx';
import { Monogram } from '../components/Photo.jsx';
import { StoryPhoto, StoryCard, SectionTag, SaveButton } from '../components/Stories.jsx';
import { ShareIcon, PlayIcon, PauseIcon, TextSizeIcon, CheckIcon } from '../components/Icons.jsx';
import { sectionById } from '../data/sections.js';
import { to } from '../lib/router.js';
import { ago, longDate } from '../lib/format.js';
import { useApp } from '../lib/store.jsx';
import { useSpeech, speechSupported } from '../lib/speech.js';
import { useNow } from '../lib/useNow.js';

const SIZES = [
  { id: 'sm', label: 'Small', px: 17 },
  { id: 'md', label: 'Default', px: 19 },
  { id: 'lg', label: 'Large', px: 22 },
];

function readSize() {
  try {
    return localStorage.getItem('usnews7:size') || 'md';
  } catch {
    return 'md';
  }
}

function Progress() {
  const bar = useRef(null);
  useEffect(() => {
    let raf = 0;
    const update = () => {
      raf = 0;
      const el = document.querySelector('.story-body');
      if (!el || !bar.current) return;
      const r = el.getBoundingClientRect();
      const total = r.height - window.innerHeight * 0.6;
      const p = Math.min(1, Math.max(0, -r.top / Math.max(1, total)));
      bar.current.style.transform = `scaleX(${p})`;
    };
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(update);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    update();
    return () => {
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
      cancelAnimationFrame(raf);
    };
  }, []);
  return <div className="progress" aria-hidden="true"><i ref={bar} /></div>;
}

/** Floating reader toolbar: listen, save, share and text size.
 *
 * The toolbar is fixed to the bottom of the viewport, so it sits
 * over body text while the reader scrolls — the live screenshots
 * show it covering words mid-article ("...played in doubles,
 * pad...", "...keep the ball in play") and across the "Up next"
 * boundary, and its old translucent background let text show
 * through underneath. The 120px bottom padding on .story-layout
 * only frees the END of the story. So the dock now auto-hides
 * while the reader scrolls down through the story and slides back
 * the moment they scroll up (or reach the top): the tools are
 * there when reached for and never sit over text being read. It
 * stays put while audio is playing or the text-size menu is open,
 * so a control the reader is using never slides away under them.
 * The background is solid white, never translucent, for the same
 * legibility reason as the top bar. */
function Dock({ story, body, size, setSize }) {
  const { toast } = useApp();
  const parts = [story.title, story.dek, ...body.map((b) => (typeof b === 'string' ? b : b.text))];
  const { playing, play, stop } = useSpeech(parts);
  const [sizeOpen, setSizeOpen] = useState(false);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    let lastY = window.scrollY;
    let raf = 0;
    const onScroll = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        const y = window.scrollY;
        const dy = y - lastY;
        lastY = y;
        if (playing || sizeOpen) {
          setHidden(false);
          return;
        }
        if (y > 120 && dy > 0) setHidden(true);
        else if (dy < 0 || y <= 120) setHidden(false);
      });
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.removeEventListener('scroll', onScroll);
      cancelAnimationFrame(raf);
    };
  }, [playing, sizeOpen]);

  async function share() {
    try {
      await navigator.clipboard.writeText(`https://usnews7.com/${window.location.hash}`);
      toast('Link copied');
    } catch {
      toast('Couldn’t copy. The link is in your address bar.');
    }
  }

  return (
    <div className={`dock${hidden ? ' is-hidden' : ''}`} role="toolbar" aria-label="Story tools" inert={hidden ? true : undefined}>
      <button type="button" className={`dock-btn ${playing ? 'is-on' : ''}`} onClick={() => (playing ? stop() : play())} disabled={!speechSupported}>
        {playing ? <PauseIcon /> : <PlayIcon />}
        <span>{playing ? 'Stop' : 'Listen'}</span>
      </button>
      <SaveButton story={story} />
      <button type="button" className="dock-btn" onClick={share}>
        <ShareIcon />
        <span>Share</span>
      </button>
      <div className="dock-size">
        <button type="button" className="dock-btn" aria-expanded={sizeOpen} aria-controls="size-menu" onClick={() => setSizeOpen((o) => !o)}>
          <TextSizeIcon />
          <span className="sr-only">Text size</span>
        </button>
        {sizeOpen && (
          <div id="size-menu" className="size-menu" role="group" aria-label="Text size">
            {SIZES.map((s) => (
              <button
                key={s.id}
                type="button"
                aria-pressed={size === s.id}
                onClick={() => {
                  setSize(s.id);
                  setSizeOpen(false);
                }}
                style={{ fontSize: `${s.px - 3}px` }}
              >
                {s.label}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function Block({ block }) {
  if (typeof block === 'string') return <p>{block}</p>;
  if (block.type === 'h') return <h2>{block.text}</h2>;
  if (block.type === 'quote')
    return (
      <figure className="pull">
        <blockquote>{block.text}</blockquote>
        <figcaption>{block.by}</figcaption>
      </figure>
    );
  return null;
}

// Photo credits arrive as a licence dump (up to ~280 chars, e.g.
// "... is licensed under CC BY 2.0. To view a copy of this license,
// visit https://..."). Show the work + photographer only.
function shortCredit(credit) {
  const cut = credit.search(/\s+is (licensed under|marked with)\b/i);
  return (cut === -1 ? credit : credit.slice(0, cut)).trim();
}

// Key points repeat the dek in most stories (the dek is also the
// first summary item and the body's opening line). Drop any point
// identical to the dek, plus exact duplicates; an empty list hides
// the panel.
function keyPoints(story) {
  const seen = new Set();
  return (story.summary || []).filter(
    (s) => s !== story.dek && !seen.has(s) && seen.add(s),
  );
}

// Remove `sentence` from the start of `block` when it is the
// block's leading sentence (whitespace/case-insensitive match).
// Returns the remainder, null when the block was exactly the
// sentence, or the block unchanged when it does not open with it
// (including when the sentence is only a prefix of a longer word).
function stripLeadingSentence(block, sentence) {
  const words = (sentence || '').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return block;
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`^\\s*${words.map(esc).join('\\s+')}`, 'i');
  const m = block.match(re);
  if (!m) return block;
  const rest = block.slice(m[0].length);
  if (rest && !/^\s/.test(rest)) return block;
  const trimmed = rest.trim();
  return trimmed || null;
}

// Body blocks with the dek and Key points stripped from the body
// text (Fix 4, 2026-12-03): the dek is the body's first sentence
// and each Key point is the first sentence of a body paragraph, so
// rendering the dek + Key points panel above the full body repeats
// them verbatim (Semrush confirmed site-wide). The dek and Key
// points still render in their own places; only the repetition
// inside the body goes away, at render time. The stored body is
// untouched. A block that IS the dek / a Key point is dropped; a
// paragraph that merely OPENS with one keeps its remaining
// sentences. Subheads are never touched, and each sentence is
// stripped at most once, from the first block that opens with it.
function dedupBody(story) {
  const remaining = [...keyPoints(story)];
  const dek = (story.dek || '').trim();
  const out = [];
  let firstTextSeen = false;
  for (const block of story.body || []) {
    if (typeof block !== 'string') {
      out.push(block);
      continue;
    }
    let text = block;
    if (!firstTextSeen) {
      firstTextSeen = true;
      if (dek) {
        const stripped = stripLeadingSentence(text, dek);
        if (stripped === null) continue;
        text = stripped;
      }
    }
    for (const point of [...remaining]) {
      const stripped = stripLeadingSentence(text, point);
      if (stripped === text) continue;
      remaining.splice(remaining.indexOf(point), 1);
      if (stripped === null) {
        text = null;
        break;
      }
      text = stripped;
    }
    if (text) out.push(text);
  }
  return out;
}

export default function Article({ story, data }) {
  const [size, setSizeState] = useState(readSize);
  const now = useNow();
  const section = sectionById[story.section];
  const related = data.latest.filter((s) => s.section === story.section && s.id !== story.id).slice(0, 3);
  const fill = related.length < 3 ? data.latest.filter((s) => s.id !== story.id && !related.includes(s)).slice(0, 3 - related.length) : [];
  const more = [...related, ...fill];
  // Audit fix (2026-12-03, item 4): a section with more than one
  // page of stories (50 per page) links its page 2 here, mirroring
  // the pre-rendered article pages — the pagination pages need a
  // second incoming link (the hub page 1 alone counts as one).
  const sectionCount = data.latest.filter((s) => s.section === story.section).length;
  const hasOlderPage = sectionCount > 50;
  // Design fix (2026-12-03, S-05): a section with 3+ pages also
  // links pages 3..N here, mirroring the pre-rendered article
  // pages — deep pagination is reachable from an article instead
  // of only via page 2's nav.
  const totalPages = Math.ceil(sectionCount / 50);
  const idx = data.latest.findIndex((s) => s.id === story.id);
  const next = data.latest[(idx + 1) % data.latest.length];

  function setSize(id) {
    setSizeState(id);
    try {
      localStorage.setItem('usnews7:size', id);
    } catch {
      /* ignore */
    }
  }

  const px = SIZES.find((s) => s.id === size)?.px ?? 19;
  // Fix 4: the body rendered below (and read aloud by Listen) is
  // the deduped body — the dek and Key points appear once, in
  // their own places above, not again as body paragraphs.
  const body = dedupBody(story);

  return (
    <article className={`story s-${story.section}`}>
      <title>{`${story.title} | USNews7`}</title>
      <meta name="description" content={story.dek} />
      <Progress />

      <header className="story-head wrap">
        <nav className="crumbs" aria-label="Breadcrumb">
          <a href={to.home}>Home</a>
          <span aria-hidden="true">/</span>
          <a href={to.section(section.id)}>{section.name}</a>
        </nav>
        <div className="story-tags">
          <SectionTag story={story} />
          {story.live && <span className="chip-live is-light"><i className="pulse" aria-hidden="true" />Live updates</span>}
        </div>
        <h1 className="story-title">{story.title}</h1>
        <p className="story-dek">{story.dek}</p>
        <div className="byline">
          <Monogram name={story.author.name} />
          <div>
            <p className="byline-name">By {story.author.name}</p>
            <p className="byline-role">
              <span>{story.author.role}</span>
              <time dateTime={story.published.toISOString()} title={longDate(story.published)}>Updated {ago(story.published, now).toLowerCase()}</time>
              <span>{story.readMins} min read</span>
            </p>
          </div>
        </div>
      </header>

      {story.image && (
        <figure className="wrap story-figure">
          <StoryPhoto story={story} className="story-photo" priority sizes="(max-width: 760px) 100vw, 1320px" />
          {story.imageCredit && <figcaption>{shortCredit(story.imageCredit)}</figcaption>}
        </figure>
      )}

      <div className="story-layout wrap">
        <div className="story-body" style={{ '--read-size': `${px}px` }}>
          {keyPoints(story).length > 0 && (
            <aside className="keypoints" aria-label="Key points">
              <h2>Key points</h2>
              <ul>
                {keyPoints(story).map((s) => (
                  <li key={s}><CheckIcon />{s}</li>
                ))}
              </ul>
            </aside>
          )}
          {body.map((b, i) => (
            <Block key={i} block={b} />
          ))}
          {story.live && <LivePanel data={data} storyId={story.id} title={story.title} variant="inline" />}
        </div>
      </div>

      <section className="more wrap" aria-labelledby="more-h">
        <div className="band-head">
          <h2 id="more-h">More in {section.name}</h2>
          {hasOlderPage && (
            <a href={to.sectionPage(section.id, 2)}>Older {section.name} stories</a>
          )}
          {totalPages >= 3 && Array.from({ length: totalPages - 2 }, (_, i) => i + 3).map((p) => (
            <a key={p} href={to.sectionPage(section.id, p)}>Page {p}</a>
          ))}
          <a href={to.section(section.id)}>See all</a>
        </div>
        <div className="more-grid">
          {more.map((s) => (
            <StoryCard key={s.id} story={s} size="sm" />
          ))}
        </div>
      </section>

      {/* With a single story in the newsroom, "next" IS this story —
          a link to itself that does nothing when tapped. Hide it. */}
      {next.id !== story.id && (
      <a className={`next wrap${next.image ? '' : ' is-no-media'}`} href={to.story(next.id)}>
        <div className="next-text">
          <p className="next-label">Up next</p>
          <p className="next-title">{next.title}</p>
          <p className="next-dek">{next.dek}</p>
        </div>
        <StoryPhoto story={next} className="next-photo" sizes="(max-width: 760px) 100vw, 40vw" />
      </a>
      )}

      <Dock story={story} body={body} size={size} setSize={setSize} />
    </article>
  );
}
