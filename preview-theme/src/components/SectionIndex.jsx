import { clock } from '../lib/format.js';
import { to } from '../lib/router.js';

// Text-only section index (§5.4): big name left, 3 headline rows right.
export default function SectionIndex({ blocks }) {
  const shown = blocks.filter((b) => b.stories.length > 0);
  if (shown.length === 0) return null;
  return (
    <section className="section-index" aria-label="Sections">
      {shown.map(({ section, stories }) => (
        <div className="section-index-row" key={section.id}>
          <div className="section-index-left">
            <h2>
              <a href={to.section(section.id)}>{section.name}</a>
            </h2>
            <p>{section.blurb}</p>
            <a className="mono-link" href={to.section(section.id)}>
              ALL {section.name.toUpperCase()} →
            </a>
          </div>
          <ul className="section-index-list">
            {stories.map((s) => (
              <li key={s.id}>
                <span className="section-index-time">{clock(s.published)}</span>
                <a href={to.story(s.id)}>{s.title}</a>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
