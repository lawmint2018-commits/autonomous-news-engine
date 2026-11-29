import { to } from '../lib/router.js';
import { longDate } from '../lib/format.js';
import { useSpeech, speechSupported } from '../lib/speech.js';
import { PlayIcon, PauseIcon } from './Icons.jsx';
import { Monogram } from './Photo.jsx';

const WAVE = [8, 14, 22, 12, 26, 18, 10, 24, 16, 28, 12, 20, 10, 16, 22, 8, 18, 24, 12, 6, 14, 20, 10, 16];

// NOTE: there is no "Most read" rail. The engine keeps no readership
// data, and read counts must never be invented — so the rail is gone,
// not faked with recency.

/** Today's 7, read aloud by the browser's own speech engine. */
export function Briefing({ stories }) {
  const parts = [
    `Here is your USNews7 briefing for ${longDate()}.`,
    ...stories.map((s) => `${s.title}. ${s.dek}`),
    'That’s the briefing. Thanks for listening to USNews7.',
  ];
  const { playing, index, play, stop } = useSpeech(parts);
  const current = index - 1;
  const now = stories[Math.max(0, current)];

  return (
    <section className={`briefing ${playing ? 'is-playing' : ''}`} aria-labelledby="briefing-h">
      <div className="briefing-top">
        <button
          type="button"
          className="briefing-play"
          onClick={() => (playing ? stop() : play())}
          disabled={!speechSupported}
          aria-label={playing ? 'Stop the briefing' : 'Play the briefing'}
        >
          {playing ? <PauseIcon /> : <PlayIcon />}
        </button>
        <div>
          <h2 id="briefing-h" className="briefing-title">Listen to Today’s 7</h2>
          <p className="briefing-sub">
            {!speechSupported ? 'Audio isn’t available in this browser' : playing ? `Now playing: ${now.title}` : 'About three minutes, read aloud'}
          </p>
        </div>
      </div>
      <div className="wave" aria-hidden="true">
        {WAVE.map((h, i) => (
          <i key={i} style={{ '--i': i, '--h': `${h}px` }} />
        ))}
      </div>
    </section>
  );
}

export function OpinionBand({ stories }) {
  return (
    <section className="opinion-band" aria-labelledby="opinion-h">
      <div className="wrap">
        <div className="band-head">
          <h2 id="opinion-h">Opinion</h2>
          <a href={to.section('opinion')}>All columns</a>
        </div>
        <div className="opinion-grid">
          {stories.map((s) => (
            <article key={s.id} className="opinion">
              <a className="card-link" href={to.story(s.id)} aria-label={s.title} />
              <h3>{s.title}</h3>
              <p className="opinion-dek">{s.dek}</p>
              <div className="opinion-who">
                <Monogram name={s.author.name} />
                <div>
                  <p className="opinion-name">{s.author.name}</p>
                  <p className="opinion-role">{s.author.role}</p>
                </div>
              </div>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}
