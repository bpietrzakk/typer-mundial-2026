import { createElement, useEffect, useState } from 'react';
import { useAuth } from '../hooks/useAuth';
import { reloadOnce } from './lazyPage';

// loads pages/appScreens without React.lazy: a lazy component shows its
// placeholder for a moment even when the code is already there
let screens = null;
let pending = null;

// one download for everybody who asks. a failed one is forgotten, so the next
// ask tries again
export function loadAppScreens() {
  pending ??= import('../pages/appScreens').then(
    (mod) => { screens = mod; return mod; },
    (err) => { pending = null; throw err; },
  );
  return pending;
}

// a component from that chunk. only render it once useAppStarting() says false
export const appScreen = (name) => function AppScreen(props) {
  return createElement(screens[name], props);
};

// true while we don't know who is here, or the player's screens are still on
// the way. one answer for both, so the player sees one spinner
export function useAppStarting() {
  const { isLoggedIn, loading } = useAuth();
  const [loaded, setLoaded] = useState(screens);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!isLoggedIn || loaded) return;
    loadAppScreens().then(setLoaded, async (err) => {
      if (!(await reloadOnce())) setError(err);
    });
  }, [isLoggedIn, loaded]);

  if (error) throw error;
  return loading || (isLoggedIn && !loaded);
}
