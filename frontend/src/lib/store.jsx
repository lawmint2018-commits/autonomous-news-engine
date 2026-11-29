import { createContext, use, useCallback, useMemo, useRef, useState } from 'react';
import { loadSaved, persistSaved } from './api.js';

/*
 * App-wide state: saved stories, toasts and the search palette.
 * React 19: contexts render directly as providers (<Ctx value>) and are read with use().
 */

const AppContext = createContext(null);

export function AppProvider({ children }) {
  const [saved, setSaved] = useState(loadSaved);
  const [toasts, setToasts] = useState([]);
  const [searchOpen, setSearchOpen] = useState(false);
  const toastId = useRef(0);

  const toast = useCallback((message) => {
    const id = ++toastId.current;
    setToasts((t) => [...t.slice(-2), { id, message }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 2600);
  }, []);

  const savedRef = useRef(saved);
  savedRef.current = saved;

  // Resolves after the (simulated) server write; callers wrap it in a transition
  // and show the result immediately with useOptimistic.
  const toggleSaved = useCallback(
    async (id) => {
      const current = savedRef.current;
      const willSave = !current.includes(id);
      const next = willSave ? [id, ...current] : current.filter((x) => x !== id);
      savedRef.current = next;
      await persistSaved(next);
      setSaved(next);
      toast(willSave ? 'Saved to your list' : 'Removed from saved');
    },
    [toast],
  );

  const value = useMemo(
    () => ({ saved, toggleSaved, toasts, toast, searchOpen, setSearchOpen }),
    [saved, toggleSaved, toasts, toast, searchOpen],
  );

  return <AppContext value={value}>{children}</AppContext>;
}

export function useApp() {
  const ctx = use(AppContext);
  if (!ctx) throw new Error('useApp must be used inside <AppProvider>');
  return ctx;
}
