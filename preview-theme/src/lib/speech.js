import { useEffect, useRef, useState } from 'react';

/*
 * Read text aloud with the browser's built-in speech engine.
 * `parts` is an array of strings; `index` tracks which one is being spoken.
 */
export const speechSupported = typeof window !== 'undefined' && 'speechSynthesis' in window;

export function useSpeech(parts) {
  const [state, setState] = useState({ playing: false, index: -1 });
  const session = useRef(0);

  function stop() {
    session.current++;
    try {
      window.speechSynthesis.cancel();
    } catch {
      /* ignore */
    }
    setState({ playing: false, index: -1 });
  }

  function play() {
    if (!speechSupported) return false;
    stop();
    const id = ++session.current;
    const voices = window.speechSynthesis.getVoices();
    const voice = voices.find((v) => /en[-_](GB|US)/i.test(v.lang) && /natural|premium|enhanced|google/i.test(v.name)) ||
      voices.find((v) => /^en/i.test(v.lang));
    const speakAt = (i) => {
      if (id !== session.current) return;
      if (i >= parts.length) {
        setState({ playing: false, index: -1 });
        return;
      }
      const u = new SpeechSynthesisUtterance(parts[i]);
      if (voice) u.voice = voice;
      u.rate = 1.02;
      u.onend = () => speakAt(i + 1);
      u.onerror = () => id === session.current && setState({ playing: false, index: -1 });
      setState({ playing: true, index: i });
      window.speechSynthesis.speak(u);
    };
    try {
      speakAt(0);
      return true;
    } catch {
      setState({ playing: false, index: -1 });
      return false;
    }
  }

  useEffect(() => () => {
    session.current++;
    try {
      window.speechSynthesis?.cancel();
    } catch {
      /* ignore */
    }
  }, []);

  return { ...state, play, stop };
}
