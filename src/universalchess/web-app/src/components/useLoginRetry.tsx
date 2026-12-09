import { useCallback, useEffect, useRef, useState } from 'react';
import { holdActionForLogin, holdReadForLogin, type LoginRetry } from '../stores/loginPromptStore';

/**
 * Login prompt and replay for a request the board refused with 401.
 *
 * The request is handed to the app's one login dialog (`LoginPrompt`), which
 * re-sends it once the board accepts the login and drops it on Cancel.
 *
 * Callers hand `requireLogin` the response and a closure that re-sends the same
 * request:
 *
 *     const { requireLogin } = useLoginRetry();
 *
 *     const save = useCallback(async () => {
 *       // Compute the request once, so the replay is identical and the user is
 *       // not asked to redo an edit or re-answer a confirmation.
 *       const submit = async (): Promise<void> => {
 *         const response = await apiFetch(url, { method: 'POST' });
 *         if (requireLogin(response, submit)) return;
 *         ...
 *       };
 *       await submit();
 *     }, [requireLogin]);
 *
 * A read the page makes as it loads goes through `requireLoginToLoad` instead,
 * with the load itself as the retry. It opens the same dialog, but not again on
 * a page where the user cancelled it, so the caller must still show its
 * signed-out state and a Login button (`promptLogin`).
 *
 * The retry is a closure rather than a description of the request because the
 * actions differ in shape -- a file, an engine name, a move, nothing at all --
 * and a named inner function lets each call site queue itself without a
 * component-level callback having to depend on itself.
 */

export interface UseLoginRetryOptions {
  /**
   * Run when the user cancels the dialog, abandoning this caller's action.
   *
   * For callers that showed something on the strength of the request going
   * through -- an optimistic board frame, say -- this is where that is undone.
   */
  onAbandon?: () => void;
}

export interface UseLoginRetry {
  /**
   * True when `response` was a 401: `retry` is held and the dialog is open,
   * and the caller must stop. False for every other status, so the caller's own
   * error handling runs unchanged.
   */
  requireLogin: (response: Pick<Response, 'status'>, retry: LoginRetry) => boolean;
  /**
   * Hold `retry` and open the dialog unconditionally.
   *
   * For a Login button, and for callers with no fetch Response to inspect: an
   * XHR upload reading `xhr.status`, or a request not attempted at all because
   * nobody is signed in. Prefer `requireLogin` where there is a response.
   */
  promptLogin: (retry: LoginRetry) => void;
  /**
   * True when `response` was a 401 to a read the page made as it loaded. The
   * caller shows its signed-out state; `reload` runs after a login if the
   * dialog opened for it. Pass a stable function, which identifies the read.
   */
  requireLoginToLoad: (response: Pick<Response, 'status'>, reload: LoginRetry) => boolean;
}

export function useLoginRetry({ onAbandon }: UseLoginRetryOptions = {}): UseLoginRetry {
  // One held action per caller: a second refusal replaces the first, which the
  // user can no longer have meant once they pressed something else.
  const [actionKey] = useState(() => ({}));
  // Read through a ref so the functions below keep their identity: callers list
  // them as dependencies of their loads, which would otherwise re-run each render.
  const onAbandonRef = useRef(onAbandon);
  useEffect(() => {
    onAbandonRef.current = onAbandon;
  }, [onAbandon]);

  const promptLogin = useCallback((retry: LoginRetry) => {
    holdActionForLogin(actionKey, { retry, onAbandon: () => onAbandonRef.current?.() });
  }, [actionKey]);

  const requireLogin = useCallback((response: Pick<Response, 'status'>, retry: LoginRetry) => {
    if (response.status !== 401) return false;
    promptLogin(retry);
    return true;
  }, [promptLogin]);

  const requireLoginToLoad = useCallback((response: Pick<Response, 'status'>, reload: LoginRetry) => {
    if (response.status !== 401) return false;
    holdReadForLogin(reload, { retry: reload });
    return true;
  }, []);

  return { requireLogin, promptLogin, requireLoginToLoad };
}
