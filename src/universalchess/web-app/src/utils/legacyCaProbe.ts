/**
 * Decide which certificate banner a browser sees from its two trust checks.
 *
 * The old-root probe (:8443) serves a certificate signed by the board's old
 * mkcert root; the readiness check (:8444) always serves the new leaf. With
 * whether the board still serves the old root's certificate on 443 (the
 * bridge), they select one of four cases:
 *
 *   install          trusts neither: install the certificate (dismissable)
 *   migrate          old root only: install the new certificate
 *   ready-to-switch  new certificate trusted during the bridge: switch
 *   remove-old       switched, old root still trusted: remove it
 *
 * "Remove the old root" is never shown during the bridge, where removing it
 * cuts this browser off, nor to a browser without the new certificate, which
 * it would leave trusting nothing.
 *
 * A failed probe fetch is ambiguous: the browser rejected the certificate, or
 * nothing was listening. Only a listener that is up and a probe URL that
 * covers this host make a failure mean "rejected". A check that timed out is
 * not evidence either way.
 */

export type ProbeResult = 'trusted' | 'rejected' | 'unavailable';

export type NewLeafTrust = 'trusted' | 'rejected' | 'unknown';

export type CertificateBanner = 'install' | 'migrate' | 'ready-to-switch' | 'remove-old' | 'none';

/**
 * How a trust check ended. ``failed`` is a prompt failure, which is how a
 * browser refuses an untrusted certificate; ``timed-out`` proves nothing.
 */
export type CheckOutcome = 'passed' | 'failed' | 'timed-out';

/** A probe that timed out is ``unavailable``: it shows neither trust nor rejection. */
export function classifyProbe(observed: {
  hasProbeUrl: boolean;
  listenerUp: boolean;
  outcome: CheckOutcome;
}): ProbeResult {
  if (!observed.hasProbeUrl || !observed.listenerUp) return 'unavailable';
  const byOutcome = {
    passed: 'trusted',
    failed: 'rejected',
    'timed-out': 'unavailable',
  } satisfies Record<CheckOutcome, ProbeResult>;
  return byOutcome[observed.outcome];
}

/**
 * Only a completed fetch of the new leaf's readiness URL proves trust. Without
 * a URL nothing was checked, and a timed-out check proves nothing, so both
 * are ``unknown``.
 */
export function classifyNewLeaf(observed: { hasReadyUrl: boolean; outcome: CheckOutcome }): NewLeafTrust {
  if (!observed.hasReadyUrl) return 'unknown';
  const byOutcome = {
    passed: 'trusted',
    failed: 'rejected',
    'timed-out': 'unknown',
  } satisfies Record<CheckOutcome, NewLeafTrust>;
  return byOutcome[observed.outcome];
}

export function certificateBanner(input: {
  oldRoot: ProbeResult;
  newLeaf: NewLeafTrust;
  bridgeActive: boolean;
}): CertificateBanner {
  const trustsOldRoot = input.oldRoot === 'trusted';
  if (input.newLeaf === 'rejected') return trustsOldRoot ? 'migrate' : 'install';
  if (input.bridgeActive) return input.newLeaf === 'trusted' ? 'ready-to-switch' : 'none';
  return trustsOldRoot ? 'remove-old' : 'none';
}
