import { useEffect, useState } from 'react';
import { clock } from '../lib/format.js';
import { to } from '../lib/router.js';

// Ticker strip (§4.4): red WIRE label, one rotating item every 6 s,
// fade on change, pauses on hover/focus. Hidden when ticker is empty.
export default function Ticker({ ticker, updatedAt }) {
  const [idx, setIdx] = useState(0);
  const [paused, setPaused] = useState(false);
  const [visible, setVisible] = useState(true);
  const items = ticker || [];

  useEffect(() => {
    setIdx(0);
  }, [items.length]);

  useEffect(() => {
    if (paused || items.length < 2) return undefined;
    const t = setInterval(() => {
      setVisible(false);
      setTimeout(() => {
        setIdx((i) => (i + 1) % items.length);
        setVisible(true);
      }, 200);
    }, 6000);
    return () => clearInterval(t);
  }, [paused, items.length]);

  if (items.length === 0) return null;
  const item = items[idx % items.length];
  return (
    <div
      className="ticker"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      <span className="ticker-label">WIRE</span>
      <a className={`ticker-item${visible ? ' is-visible' : ''}`} href={item.story ? to.story(item.story) : to.home}>
        {item.text}
      </a>
      {updatedAt && <span className="ticker-updated">UPDATED {clock(updatedAt)}</span>}
    </div>
  );
}
