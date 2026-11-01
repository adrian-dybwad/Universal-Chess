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
 * After the bridge a trusting browser sees only the red warning.
 * ca_install.html mirrors this logic, because it is served over plain HTTP and
 * cannot load the app bundle.
 */

export type ProbeResult = 'trusted' | 'rejected' | 'unavailable';

export type BridgeReadiness = 'inactive' | 'ready' | 'not-ready';

export type TrustWarning = 'danger' | 'danger-bridge' | 'none';

export type StatusBanner = 'bridge-ready' | 'bridge-install' | 'notice' | 'none';

export function classifyProbe(observed: {
  hasProbeUrl: boolean;
  listenerUp: boolean;
  fetchOk: boolean;
}): ProbeResult {
  if (!observed.hasProbeUrl || !observed.listenerUp) return 'unavailable';
  return observed.fetchOk ? 'trusted' : 'rejected';
}

/** Only a completed fetch of the new leaf's readiness URL shows this browser is ready. */
export function classifyBridge(observed: {
  bridgeActive: boolean;
  hasReadyUrl: boolean;
  fetchOk: boolean;
}): BridgeReadiness {
  if (!observed.bridgeActive) return 'inactive';
  return observed.hasReadyUrl && observed.fetchOk ? 'ready' : 'not-ready';
}

const BRIDGE_STATUS = {
  ready: 'bridge-ready',
  'not-ready': 'bridge-install',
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
