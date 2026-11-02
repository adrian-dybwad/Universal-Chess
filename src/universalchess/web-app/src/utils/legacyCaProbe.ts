/**
 * Decide which legacy-CA banners a browser sees from the trust checks' outcomes.
 *
 * A failed probe fetch is ambiguous: the browser rejected the old root's
 * certificate, or nothing was listening. Only a listener that is up and a probe
 * URL that covers this host make a failure mean "rejected"; anything else is
 * "unavailable", which shows the general notice instead of an all-clear.
 *
 * There are two slots. The red warning appears whenever the probe proves this
 * browser trusts the old root, during the bridge too, and is never hidden by
 * dismissal. The status banner carries the next step. During the bridge the
 * board serves the old root's certificate on 443, so the red warning says to
 * remove the root after the switch (removing it first cuts this browser off),
 * and the status banner guides installing the new certificate and switching.
 * After the bridge a trusting browser sees only the red warning. A check that
 * timed out is not evidence either way, so it never produces a red warning,
 * an install banner, or the switch.
 * ca_install.html mirrors this logic, because it is served over plain HTTP and
 * cannot load the app bundle.
 */

export type ProbeResult = 'trusted' | 'rejected' | 'unavailable';

export type BridgeReadiness = 'inactive' | 'ready' | 'not-ready' | 'unknown';

export type TrustWarning = 'danger' | 'danger-bridge' | 'none';

export type StatusBanner = 'bridge-ready' | 'bridge-install' | 'notice' | 'none';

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
 * Only a completed fetch of the new leaf's readiness URL shows this browser is
 * ready; one that timed out leaves readiness ``unknown``, so neither the
 * install banner nor the switch is shown on it.
 */
export function classifyBridge(observed: {
  bridgeActive: boolean;
  hasReadyUrl: boolean;
  outcome: CheckOutcome;
}): BridgeReadiness {
  if (!observed.bridgeActive) return 'inactive';
  if (!observed.hasReadyUrl) return 'not-ready';
  const byOutcome = {
    passed: 'ready',
    failed: 'not-ready',
    'timed-out': 'unknown',
  } satisfies Record<CheckOutcome, BridgeReadiness>;
  return byOutcome[observed.outcome];
}

const BRIDGE_STATUS = {
  ready: 'bridge-ready',
  'not-ready': 'bridge-install',
  unknown: 'none',
} satisfies Record<Exclude<BridgeReadiness, 'inactive'>, StatusBanner>;

export function legacyCaBanners(input: {
  probe: ProbeResult;
  noticeDismissed: boolean;
  bridge: BridgeReadiness;
}): { warning: TrustWarning; status: StatusBanner } {
  const trusted = input.probe === 'trusted';
  if (input.bridge !== 'inactive') {
    return { warning: trusted ? 'danger-bridge' : 'none', status: BRIDGE_STATUS[input.bridge] };
  }
  if (trusted) return { warning: 'danger', status: 'none' };
  const showNotice = input.probe === 'unavailable' && !input.noticeDismissed;
  return { warning: 'none', status: showNotice ? 'notice' : 'none' };
}
