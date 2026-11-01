/**
 * Pure probe classification for the legacy-CA warning banner.
 *
 * Why: a failed fetch is ambiguous (TLS rejected vs nothing listening). Treating
 * "unavailable" as "CA removed" would hide the danger banner while the old root
 * was still trusted; treating every failure as danger would nag forever when
 * the probe listener is down.
 */
import { describe, expect, it } from 'vitest';
import { bannerVariant, classifyBridge, classifyProbe } from './legacyCaProbe';

describe('LegacyCaBanner probe classification', () => {
  it('reports trusted only when the probe listener is up and the fetch succeeds', () => {
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: true, fetchOk: true }),
    ).toBe('trusted');
    expect(bannerVariant({ probe: 'trusted', noticeDismissed: true, bridge: 'inactive' })).toBe('danger');
    expect(bannerVariant({ probe: 'trusted', noticeDismissed: false, bridge: 'inactive' })).toBe('danger');
  });

  it('reports rejected when the listener is up but the fetch fails', () => {
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: true, fetchOk: false }),
    ).toBe('rejected');
    expect(bannerVariant({ probe: 'rejected', noticeDismissed: false, bridge: 'inactive' })).toBe('none');
  });

  it('reports unavailable when there is no probe URL or listener', () => {
    expect(
      classifyProbe({ hasProbeUrl: false, listenerUp: true, fetchOk: false }),
    ).toBe('unavailable');
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: false, fetchOk: false }),
    ).toBe('unavailable');
    expect(bannerVariant({ probe: 'unavailable', noticeDismissed: false, bridge: 'inactive' })).toBe('notice');
    expect(bannerVariant({ probe: 'unavailable', noticeDismissed: true, bridge: 'inactive' })).toBe('none');
  });
});

/*
 * Bridge: an upgraded board serves the old-root-signed certificate on 443
 * until the owner switches. The readiness check fetches the new leaf on :8444.
 */
describe('legacy CA bridge readiness', () => {
  it.each([
    // Why: once the switch happened there is nothing to get ready for.
    // Regression: switch controls shown after the switch.
    [{ bridgeActive: false, hasReadyUrl: true, fetchOk: true }, 'inactive'],
    // Why: only a completed fetch to the new leaf proves this browser trusts it.
    // Regression: a browser that would be stranded is offered the switch.
    [{ bridgeActive: true, hasReadyUrl: true, fetchOk: true }, 'ready'],
    [{ bridgeActive: true, hasReadyUrl: true, fetchOk: false }, 'not-ready'],
    // Why: with no readiness URL (the page was opened by an address the leaf
    // does not cover) trust cannot be shown, so the switch must stay closed.
    // Regression: 'ready' without a successful fetch.
    [{ bridgeActive: true, hasReadyUrl: false, fetchOk: false }, 'not-ready'],
  ] as const)('classifies %o as %s', (observed, expected) => {
    expect(classifyBridge(observed)).toBe(expected);
  });
});

describe('legacy CA banner variant', () => {
  const probes = ['trusted', 'rejected', 'unavailable'] as const;

  it.each(probes)(
    'shows bridge-ready for a ready browser whatever the probe says (%s)',
    (probe) => {
      // Why: during the bridge the page itself arrived over the old root's
      // certificate, so "remove the old root" would break the board for this
      // browser. Regression: 'danger' mid-bridge.
      expect(bannerVariant({ probe, noticeDismissed: true, bridge: 'ready' })).toBe('bridge-ready');
    },
  );

  it.each(probes)('shows bridge-install for a browser that is not ready (%s)', (probe) => {
    // Why: the next step for this browser is installing the new certificate,
    // and dismissing the general notice must not hide it. Regression: 'none'
    // or 'danger' mid-bridge.
    expect(bannerVariant({ probe, noticeDismissed: true, bridge: 'not-ready' })).toBe(
      'bridge-install',
    );
  });

  it.each([
    // Why: after the switch the existing trust-probe rules apply unchanged.
    // Regression: the danger banner suppressed by dismissal, or shown to a
    // browser that rejected the old root.
    ['trusted', false, 'danger'],
    ['trusted', true, 'danger'],
    ['rejected', false, 'none'],
    ['unavailable', false, 'notice'],
    ['unavailable', true, 'none'],
  ] as const)('after the bridge, probe %s with dismissed=%s shows %s', (probe, noticeDismissed, expected) => {
    expect(bannerVariant({ probe, noticeDismissed, bridge: 'inactive' })).toBe(expected);
  });
});
