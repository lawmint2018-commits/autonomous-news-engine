import { clock, shortDate } from '../lib/format.js';
import { to } from '../lib/router.js';
import { MenuIcon } from './Icons.jsx';

// Slim solid-black 52px brand bar. Static on desktop, sticky on mobile.
export function Wordmark({ size = 20 }) {
  return (
    <a className="wordmark" href={to.home} style={{ fontSize: size }} aria-label="USNews7 — home">
      <span>US</span>
      <span>NEWS</span>
      <span className="wordmark-7">7</span>
    </a>
  );
}

export default function BrandBar({ now, onOpenMenu, menuOpen, route, readPct }) {
  const d = new Date(now);
  const tzAbbr = (() => {
    try {
      return new Intl.DateTimeFormat('en', { timeZoneName: 'short' })
        .formatToParts(d)
        .find((p) => p.type === 'timeZoneName')?.value || '';
    } catch {
      return '';
    }
  })();
  const onArticle = route && route.name === 'story';
  return (
    <header className="brand-bar">
      <Wordmark />
      <div className="brand-right">
        <span className="brand-clock" aria-label={`Current date and time: ${shortDate(d)}, ${clock(d)}`}>
          {shortDate(d)} · {clock(d)}{tzAbbr ? ` ${tzAbbr}` : ''}
        </span>
        <a className="brand-latest" href={onArticle ? `${to.home}#wire` : '#wire'}>
          Latest ↓
        </a>
        {onArticle && readPct != null && (
          <span className="brand-read" aria-label={`Read ${readPct} percent`}>READ {readPct}%</span>
        )}
        <button type="button" className="brand-menu-btn" onClick={onOpenMenu} aria-haspopup="dialog" aria-expanded={menuOpen ? 'true' : 'false'}>
          <MenuIcon /> Sections
        </button>
      </div>
    </header>
  );
}
