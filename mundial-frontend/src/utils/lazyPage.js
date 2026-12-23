import { lazy } from 'react';

// after a deploy the old chunk files are gone from the server, so a tab still on
// the old build can't load them: reload to get the new build. remembered per
// build, not for some seconds: the failure can take that long to come back
const RELOAD_KEY = `czutka-chunk-reload:${import.meta.env.VITE_BUILD_ID}`;
const CHECK_TIMEOUT_MS = 8_000;

// false for an error status, throws when there is no answer in time
async function serverAnswers() {
  // not AbortSignal.timeout: iOS 15 Safari doesn't have it
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), CHECK_TIMEOUT_MS);
  try {
    const res = await fetch('/', { method: 'HEAD', cache: 'no-store', signal: abort.signal });
    return res.ok;
  } finally {
    clearTimeout(timer);
  }
}

// true = the page is reloading. false = show the error instead
export async function reloadOnce() {
  try {
    if (sessionStorage.getItem(RELOAD_KEY)) return false;
    // offline is not a new deploy, and navigator.onLine stays true on a dead
    // signal: ask the server before leaving a page that still works
    if (!(await serverAnswers())) return false;
    sessionStorage.setItem(RELOAD_KEY, '1');
  } catch {
    // offline, no answer in time, or storage blocked (then nothing could stop a loop)
    return false;
  }
  window.location.reload();
  return true;
}

// React.lazy for a page
export function lazyPage(load) {
  return lazy(() => load().catch(async (err) => {
    // never resolves: the page is reloading anyway
    if (await reloadOnce()) return new Promise(() => {});
    throw err;
  }));
}
