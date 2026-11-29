/*
 * USNews7 identity.
 * The mark is a 7 cut from a red tile, carrying the flag inside it: two stripes
 * slice through the stroke and a star sits in the counter. The wordmark pairs a
 * tight grotesk "US" with an italic serif "News".
 */

function starPoints(cx, cy, R, r) {
  const pts = [];
  for (let i = 0; i < 10; i++) {
    const a = -Math.PI / 2 + (i * Math.PI) / 5;
    const rad = i % 2 ? r : R;
    pts.push(`${(cx + rad * Math.cos(a)).toFixed(2)},${(cy + rad * Math.sin(a)).toFixed(2)}`);
  }
  return pts.join(' ');
}

const STAR = starPoints(12.4, 25.2, 3.7, 1.55);

export function Mark({ size = 32, className = '' }) {
  return (
    <svg className={`mark ${className}`} width={size} height={size} viewBox="0 0 40 40" aria-hidden="true">
      <rect width="40" height="40" rx="11" fill="var(--red)" />
      <path d="M9.5 9.2H30.8V14.1L20.6 31.2H14.3L24.3 14.6H9.5Z" fill="#fff" />
      <rect x="17" y="19.6" width="15" height="1.7" fill="var(--red)" />
      <rect x="17" y="24.2" width="15" height="1.7" fill="var(--red)" />
      <polygon points={STAR} fill="#fff" />
    </svg>
  );
}

export default function Logo({ size = 'md' }) {
  return (
    <span className={`logo logo-${size}`}>
      <span className="logo-word" aria-hidden="true">
        <span className="logo-us">US</span>
        <span className="logo-news">News</span>
      </span>
      <Mark className="logo-mark" />
      <span className="sr-only">USNews7</span>
    </span>
  );
}
