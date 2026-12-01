import { to } from '../lib/router.js';
import { Wordmark } from './BrandBar.jsx';

// Black footer (§8). Present-only sections/topics.
export default function Footer({ sections, topics }) {
  const year = new Date().getFullYear();
  return (
    <footer className="site-footer">
      <div className="footer-inner">
        <div className="footer-grid">
          <div className="footer-brand">
            <Wordmark size={26} />
            <p className="footer-tagline">America&apos;s news, around the clock.</p>
            <p className="footer-note">
              Every story is published in full, with a real photograph, and updated as the news develops.
            </p>
          </div>
          <div className="footer-col">
            <p className="footer-label">SECTIONS</p>
            <ul>
              {sections.map((s) => (
                <li key={s.id}>
                  <a href={to.section(s.id)}>{s.name}</a>
                </li>
              ))}
            </ul>
          </div>
          <div className="footer-col">
            <p className="footer-label">FOLLOWING</p>
            <ul>
              {topics.map((t) => (
                <li key={t.id}>
                  <a href={to.topic(t.id)}>{t.name}</a>
                </li>
              ))}
              <li>
                <a href={`${to.home}#wire`}>Latest</a>
              </li>
            </ul>
          </div>
        </div>
        <div className="footer-base">
          <span>© {year} USNews7</span>
          <a href="#top" onClick={(e) => { e.preventDefault(); window.scrollTo({ top: 0, behavior: 'smooth' }); }}>
            Back to top ↑
          </a>
        </div>
      </div>
    </footer>
  );
}
