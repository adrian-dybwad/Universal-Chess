/**
 * Fetch a trust-check URL and report whether it answered, failed, or stalled.
 *
 * A browser rejects a certificate it does not trust during the handshake, so
 * a fast failure is evidence about trust. A fetch that outlasts the timeout is
 * not: after the board switches certificates, the first connection to a check
 * port has stalled past the timeout and passed on the next attempt. A stalled
 * attempt is therefore retried once, and a second stall is reported as
 * ``timed-out`` so the caller can treat the result as unknown.
 */

export const TRUST_CHECK_TIMEOUT_MS = 5000;

const ATTEMPTS = 2;

export type TrustCheckResult =
  | { outcome: 'answered'; response: Response }
  | { outcome: 'failed' }
  | { outcome: 'timed-out' };

async function attempt(url: string, mode: RequestMode): Promise<TrustCheckResult> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TRUST_CHECK_TIMEOUT_MS);
  try {
    const response = await fetch(url, { mode, cache: 'no-store', credentials: 'omit', signal: controller.signal });
    return { outcome: 'answered', response };
  } catch {
    return { outcome: controller.signal.aborted ? 'timed-out' : 'failed' };
  } finally {
    window.clearTimeout(timer);
  }
}

export async function runTrustCheck(url: string, mode: RequestMode): Promise<TrustCheckResult> {
  let result: TrustCheckResult = { outcome: 'timed-out' };
  for (let i = 0; i < ATTEMPTS && result.outcome === 'timed-out'; i += 1) {
    result = await attempt(url, mode);
  }
  return result;
}
