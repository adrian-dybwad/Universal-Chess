import { useCallback, useRef, useState } from 'react';
import { LoginDialog } from './LoginDialog';

/**
 * Run an authenticated action, opening the login dialog on 401 and retrying.
 *
 * Returns a `dialog` element the caller must render and an `onUnauthorized`
 * callback to invoke when a privileged request returns 401. The callback stores
 * the retry, surfaces the login dialog, and replays the retry once the board
 * has accepted the login. Shared by the Connectivity panel cards and the navbar
 * cast button so both get the same login-and-retry behavior.
 */
export function useAuthedAction() {
  const [loginOpen, setLoginOpen] = useState(false);
  const pending = useRef<(() => void | Promise<void>) | null>(null);

  const onUnauthorized = useCallback((retry: () => void | Promise<void>) => {
    pending.current = retry;
    setLoginOpen(true);
  }, []);

  const dialog = (
    <LoginDialog
      isOpen={loginOpen}
      onClose={() => setLoginOpen(false)}
      onSuccess={() => {
        setLoginOpen(false);
        const retry = pending.current;
        pending.current = null;
        if (retry) void retry();
      }}
    />
  );

  return { dialog, onUnauthorized };
}
