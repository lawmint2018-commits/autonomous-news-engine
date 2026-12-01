// Minimal inline SVGs only — no icon font, no emoji.

export function MenuIcon() {
  return (
    <svg width="18" height="14" viewBox="0 0 18 14" fill="none" aria-hidden="true">
      <rect y="0" width="18" height="2" fill="currentColor" />
      <rect y="6" width="18" height="2" fill="currentColor" />
      <rect y="12" width="18" height="2" fill="currentColor" />
    </svg>
  );
}

export function CloseIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2 2l12 12M14 2L2 14" stroke="currentColor" strokeWidth="2" />
    </svg>
  );
}

export function PlayIcon() {
  return (
    <svg width="12" height="14" viewBox="0 0 12 14" fill="currentColor" aria-hidden="true">
      <path d="M0 0l12 7-12 7z" />
    </svg>
  );
}

export function PauseIcon() {
  return (
    <svg width="12" height="14" viewBox="0 0 12 14" fill="currentColor" aria-hidden="true">
      <rect x="0" y="0" width="4" height="14" />
      <rect x="8" y="0" width="4" height="14" />
    </svg>
  );
}

export function BookmarkIcon({ filled }) {
  return (
    <svg width="13" height="16" viewBox="0 0 13 16" fill={filled ? 'currentColor' : 'none'} aria-hidden="true">
      <path d="M1 1h11v14l-5.5-4-5.5 4z" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export function LinkIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 15 15" fill="none" aria-hidden="true">
      <path d="M6 9a3 3 0 004.24 0l1.77-1.77a3 3 0 10-4.24-4.24L6.7 4.06M9 6a3 3 0 00-4.24 0L3 7.77a3 3 0 104.24 4.24l1.06-1.07" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export function SearchIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 15 15" fill="none" aria-hidden="true">
      <circle cx="6.5" cy="6.5" r="5" stroke="currentColor" strokeWidth="1.5" />
      <path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}
