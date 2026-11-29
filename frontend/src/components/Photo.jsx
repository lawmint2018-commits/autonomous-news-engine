/**
 * Responsive story photo. Real engine images are served from /images/:
 * a stored HD file plus a smaller thumbnail variant.
 * `src` is the full image URL; `thumb` (optional) is the smaller
 * variant for the srcset, with the measured widths in pixels.
 * Pass `priority` for the first image on screen.
 */
export default function Photo({ src, thumb, srcWidth, thumbWidth, alt = '', className = '', sizes = '(max-width: 760px) 100vw, 50vw', priority = false }) {
  const srcSet = thumb ? `${thumb} ${thumbWidth || 720}w, ${src} ${srcWidth || 1280}w` : undefined;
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
      />
    </div>
  );
}

export function Monogram({ name, className = '' }) {
  const initials = name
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
