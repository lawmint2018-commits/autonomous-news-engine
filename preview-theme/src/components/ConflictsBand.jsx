import { clock } from '../lib/format.js';
import { to } from '../lib/router.js';

// Paper Conflicts band (§5.5): one text column per war topic with stories.
export default function ConflictsBand({ topics }) {
  const shown = topics.filter((t) => t.stories.length > 0);
  if (shown.length === 0) return null;
  return (
    <section className="conflicts" aria-label="Conflicts">
      <div className="conflicts-head">
        <h2>CONFLICTS</h2>
        <span className="conflicts-note">ONGOING COVERAGE</span>
      </div>
      <div className={`conflicts-cols cols-${shown.length}`}>
        {shown.map(({ topic, stories }) => (
          <div className="conflicts-col" key={topic.id}>
            <p className="conflicts-topic">
              <a href={to.topic(topic.id)}>{topic.name}</a>
            </p>
            <ul>
              {stories.map((s) => (
                <li key={s.id}>
                  <span className="conflicts-time">{clock(s.published)}</span>
                  <a href={to.story(s.id)}>{s.title}</a>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}
