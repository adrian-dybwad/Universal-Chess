/**
 * Decide which legacy-CA banner a browser sees from the trust checks' outcomes.
 *
 * A failed probe fetch is ambiguous: the browser rejected the old root's
 * certificate, or nothing was listening. Only a listener that is up and a probe
 * URL that covers this host make a failure mean "rejected"; anything else is
 * "unavailable", which shows the general notice instead of an all-clear.
 *
 * During the bridge the board serves the old root's certificate on 443, so the
 * page itself arrived over it. "Remove the old root" would then break the board
 * for this browser; the bridge variants guide installing the new certificate
 * and switching instead. ca_install.html mirrors this logic, because it is
 * served over plain HTTP and cannot load the app bundle.
 */

export type ProbeResult = 'trusted' | 'rejected' | 'unavailable';

export type BridgeReadiness = 'inactive' | 'ready' | 'not-ready';

export type LegacyCaBannerVariant = 'bridge-ready' | 'bridge-install' | 'danger' | 'notice' | 'none';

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

/**
 * The bridge variants take precedence; after the bridge the danger variant
 * ignores dismissal, which only silences the general notice.
 */
export function bannerVariant(input: {
  probe: ProbeResult;
  noticeDismissed: boolean;
  bridge: BridgeReadiness;
}): LegacyCaBannerVariant {
  if (input.bridge === 'ready') return 'bridge-ready';
  if (input.bridge === 'not-ready') return 'bridge-install';
  if (input.probe === 'trusted') return 'danger';
  if (input.probe === 'rejected') return 'none';
  return input.noticeDismissed ? 'none' : 'notice';
}
