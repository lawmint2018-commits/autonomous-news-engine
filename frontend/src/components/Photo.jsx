/**
 * Responsive story photo. Real engine images are served from /images/:
 * a stored HD file plus a smaller thumbnail variant.
 * `src` is the full image URL; `thumb` (optional) is the smaller
 * variant for the srcset, with the measured widths in pixels.
 * Pass `priority` for the first image on screen.
 *
 * Failure handling (Visuals audit, 2026-12-01): a failed load first
 * retries once with the full-size image alone — the srcset thumbnail
 * is a different file on a different host and can 404 while the full
 * image loads — and if that also fails the <img> is replaced by a
 * neutral placeholder panel. A failed photo never shows a
 * broken-image icon and never spills its alt text out of the box.
 */
import { useState } from 'react';

export default function Photo({ src, thumb, srcWidth, thumbWidth, alt = '', className = '', sizes = '(max-width: 760px) 100vw, 50vw', priority = false }) {
  const [failed, setFailed] = useState(false);
  const [fullOnly, setFullOnly] = useState(false);
  // A reused Photo instance (list re-render) must not keep a previous
  // story's failure state.
  const [prevSrc, setPrevSrc] = useState(src);
  if (prevSrc !== src) {
    setPrevSrc(src);
    setFailed(false);
    setFullOnly(false);
  }
  const srcSet = !fullOnly && thumb ? `${thumb} ${thumbWidth || 720}w, ${src} ${srcWidth || 1280}w` : undefined;
  if (failed) {
    return (
      <div className={`photo photo-fallback ${className}`} role="img" aria-label="Photo unavailable">
        <svg className="photo-fallback-mark" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <circle cx="9" cy="10" r="2" />
          <path d="M3 18l5-5 4 4 4-4 5 5" />
        </svg>
        <span className="sr-only">Photo unavailable</span>
      </div>
    );
  }
  return (
    <div className={`photo ${className}`}>
      <img
        src={src}
        srcSet={srcSet}
        sizes={srcSet ? sizes : undefined}
        alt={alt}
        loading={priority ? 'eager' : 'lazy'}
        decoding="async"
        fetchPriority={priority ? 'high' : undefined}
        onError={() => {
          if (thumb && !fullOnly) setFullOnly(true);
          else setFailed(true);
        }}
      />
    </div>
  );
}

export function Monogram({ name, className = '' }) {
  // The newsroom byline is "USNews7 Newsroom": first letters of the
  // two words would read "UN", which matches nothing. Show the brand
  // initials instead (live screenshot 2026-12-01: byline avatar "UN").
  const initials =
    name === 'USNews7 Newsroom'
      ? 'US'
      : name
          .split(' ')
          .map((p) => p[0])
          .slice(0, 2)
          .join('');
  return (
    <span className={`monogram ${className}`} aria-hidden="true">
      {initials}
    </span>
  );
}
