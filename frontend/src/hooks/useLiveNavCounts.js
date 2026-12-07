import { useEffect } from 'react';

import api, { DATA_CHANGED_EVENT } from '../services/api';
import { useAuthStore } from '../store/authStore';

// How often the sidebar's counts are checked while the tab is open (and on screen).
const POLL_MS = 30000;
// Several actions in a row (approve all, a page reloading its lists) load the counts once.
const AFTER_CHANGE_MS = 400;

let inFlight = null;

/** Load the sidebar's counts again (GET /me/counts) into the profile the sidebar reads them from. */
export function refreshNavCounts() {
  const { isAuthenticated, profile } = useAuthStore.getState();
  if (!isAuthenticated || !profile) return Promise.resolve();
  if (!inFlight) {
    inFlight = api
      .get('/me/counts', { suppressErrorToast: true })
      .then(({ data }) => {
        const current = useAuthStore.getState().profile;
        if (current) useAuthStore.getState().setProfile({ ...current, ...data });
      })
      .catch(() => {})
      .finally(() => {
        inFlight = null;
      });
  }
  return inFlight;
}

/**
 * Keeps the sidebar's "waiting on you" counts current, without reloading the page: right after
 * anything is approved, rejected, sent back or otherwise changed (the API client announces every
 * change), every 30 seconds while the tab is on screen (new items from other people), and as soon
 * as you come back to the tab.
 */
export default function useLiveNavCounts() {
  useEffect(() => {
    let timer = null;
    const soon = () => {
      clearTimeout(timer);
      timer = setTimeout(refreshNavCounts, AFTER_CHANGE_MS);
    };
    const ifOnScreen = () => {
      if (document.visibilityState === 'visible') refreshNavCounts();
    };
    const poll = setInterval(ifOnScreen, POLL_MS);
    window.addEventListener(DATA_CHANGED_EVENT, soon);
    window.addEventListener('focus', ifOnScreen);
    document.addEventListener('visibilitychange', ifOnScreen);
    return () => {
      clearInterval(poll);
      clearTimeout(timer);
      window.removeEventListener(DATA_CHANGED_EVENT, soon);
      window.removeEventListener('focus', ifOnScreen);
      document.removeEventListener('visibilitychange', ifOnScreen);
    };
  }, []);
}
