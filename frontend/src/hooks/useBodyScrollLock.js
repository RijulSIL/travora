import { useEffect } from 'react';

// How many dialogs are holding the page still, and the page's own styles from before the first.
// Counted, so dialogs opened over each other can close in any order: the page only scrolls again
// once the last one has closed, and is never left locked.
let holders = 0;
let saved = null;

/**
 * While `isLocked`, the page behind a dialog can't scroll. The scrollbar's width is made up with
 * padding so the page doesn't shift sideways as the scrollbar disappears.
 */
export default function useBodyScrollLock(isLocked) {
  useEffect(() => {
    if (!isLocked) return undefined;
    const { body, documentElement } = document;
    if (holders === 0) {
      saved = { overflow: body.style.overflow, paddingRight: body.style.paddingRight };
      const scrollbar = window.innerWidth - documentElement.clientWidth;
      body.style.overflow = 'hidden';
      if (scrollbar > 0) body.style.paddingRight = `${scrollbar}px`;
    }
    holders += 1;
    return () => {
      holders -= 1;
      if (holders === 0 && saved) {
        body.style.overflow = saved.overflow;
        body.style.paddingRight = saved.paddingRight;
        saved = null;
      }
    };
  }, [isLocked]);
}
