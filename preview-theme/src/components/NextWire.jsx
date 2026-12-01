import { to } from '../lib/router.js';

// "NEXT IN THE WIRE" row (§6.3): label + headline + dek, no photo.
export default function NextWire({ story }) {
  if (!story) return null;
  return (
    <section className="next-wire" aria-label="Next in the wire">
      <p className="next-wire-label">NEXT IN THE WIRE</p>
      <h3>
        <a href={to.story(story.id)}>{story.title}</a>
      </h3>
      {story.dek && <p className="next-wire-dek">{story.dek}</p>}
    </section>
  );
}
