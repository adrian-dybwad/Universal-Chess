/**
 * Decide which legacy-CA warning a browser sees from the trust probe's outcome.
 *
 * A failed probe fetch is ambiguous: the browser rejected the old root's
 * certificate, or nothing was listening. Only a listener that is up and a probe
 * URL that covers this host make a failure mean "rejected"; anything else is
 * "unavailable", which shows the general notice instead of an all-clear.
 */

export type ProbeResult = 'trusted' | 'rejected' | 'unavailable';

export type LegacyCaBannerVariant = 'danger' | 'notice' | 'none';

export function classifyProbe(observed: {
  hasProbeUrl: boolean;
  listenerUp: boolean;
  fetchOk: boolean;
}): ProbeResult {
  if (!observed.hasProbeUrl || !observed.listenerUp) return 'unavailable';
  return observed.fetchOk ? 'trusted' : 'rejected';
}

/** The danger variant ignores dismissal: dismissing only silences the general notice. */
export function bannerVariant(probe: ProbeResult, noticeDismissed: boolean): LegacyCaBannerVariant {
  if (probe === 'trusted') return 'danger';
  if (probe === 'rejected') return 'none';
  return noticeDismissed ? 'none' : 'notice';
}
