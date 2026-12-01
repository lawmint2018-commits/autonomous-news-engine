import { useState } from 'react';

// Image URL resolution (§11.8): absolute URLs as-is; a /images/ value
// is deploy-relative and resolves against the raw host (the live
// deploy does not serve /images/); anything else is unresolvable and
// renders the fallback box.
const RAW_IMAGE_BASE =
  'https://raw.githubusercontent.com/lawmint2018-commits/autonomous-news-engine/main/storage/images/';

export function resolveImage(src) {
  if (typeof src !== 'string' || !src) return null;
  if (src.startsWith('/images/')) return RAW_IMAGE_BASE + src.slice('/images/'.length);
  if (/^https?:\/\//.test(src)) return src;
  return null;
}

export function FallbackBox({ ratio = '16/9', label = 'IMAGE UNAVAILABLE' }) {
  return (
    <div className="img-fallback" style={{ aspectRatio: ratio }} role="img" aria-label={label}>
      <span>{label}</span>
    </div>
  );
}

export default function StoryPhoto({ story, ratio = '16/9', priority = false, className = '' }) {
  const [failed, setFailed] = useState(false);
  const src = resolveImage(story.image);
  if (!src || failed) return <FallbackBox ratio={ratio} />;
  const thumb = resolveImage(story.imageThumb);
  return (
    <img
      className={`story-photo ${className}`}
      style={{ aspectRatio: ratio }}
      src={src}
      srcSet={thumb && thumb !== src ? `${thumb} 400w, ${src} 1024w` : undefined}
      sizes={ratio === '1/1' ? '96px' : '(max-width: 900px) 100vw, 920px'}
      alt={story.imageAlt && story.imageAlt !== story.title ? story.imageAlt : ''}
      loading={priority ? 'eager' : 'lazy'}
      decoding="async"
      onError={() => setFailed(true)}
    />
  );
}

// Square 96px thumbnail used by wire rows.
export function ThumbPhoto({ story, size = 96 }) {
  const [failed, setFailed] = useState(false);
  const src = resolveImage(story.imageThumb) || resolveImage(story.image);
  if (!src || failed) return null;
  return (
    <img
      className="wire-thumb"
      width={size}
      height={size}
      src={src}
      alt=""
      loading="lazy"
      decoding="async"
      onError={() => setFailed(true)}
    />
  );
}
