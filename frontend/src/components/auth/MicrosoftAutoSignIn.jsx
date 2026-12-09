import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { autoSignInTriedRecently, getLoginOptions, startMicrosoftSignIn } from '../../services/microsoftAuth';

const LOOP_MESSAGE =
  "We couldn't keep you signed in: you were sent to Microsoft twice in a row. Try again, or use another way to sign in.";

// Once per page load: React runs effects twice in development.
let started = false;

/**
 * Shown to a signed-out visitor who came from Simon Connect (visitSource.autoSignInAllowed), on `/`
 * or a page that needs signing in: sends them straight to Microsoft, to come back to `returnTo`.
 * If Microsoft sign-in isn't set up, shows `fallback` instead. If this tab was sent to Microsoft by
 * itself a moment ago, it shows the sign-in error page rather than going round again.
 */
export default function MicrosoftAutoSignIn({ returnTo, fallback }) {
  const navigate = useNavigate();
  const [useFallback, setUseFallback] = useState(false);

  useEffect(() => {
    let mounted = true;
    getLoginOptions()
      .catch(() => null)
      .then(async (options) => {
        if (!mounted || started) return;
        if (!options?.microsoft) {
          setUseFallback(true);
          return;
        }
        if (autoSignInTriedRecently()) {
          navigate('/sign-in-error', { replace: true, state: { error: LOOP_MESSAGE, returnTo } });
          return;
        }
        started = true;
        try {
          await startMicrosoftSignIn(options.microsoft, { returnTo, automatic: true });
        } catch (err) {
          started = false;
          if (mounted) navigate('/sign-in-error', { replace: true, state: { error: err.message, returnTo } });
        }
      });
    return () => {
      mounted = false;
    };
  }, [navigate, returnTo]);

  if (useFallback) return fallback;
  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
      Signing you in…
    </div>
  );
}
