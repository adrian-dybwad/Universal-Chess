/**
 * Pure probe classification for the legacy-CA warning banners.
 *
 * Why: a failed fetch is ambiguous (TLS rejected vs nothing listening). Treating
 * "unavailable" as "CA removed" would hide the danger banner while the old root
 * was still trusted; treating every failure as danger would nag forever when
 * the probe listener is down.
 */
import { describe, expect, it } from 'vitest';
import { classifyBridge, classifyProbe, legacyCaBanners } from './legacyCaProbe';

describe('LegacyCaBanner probe classification', () => {
  it.each([
    // Why: only a listener that is up and a completed fetch prove trust.
    // Regression: a failure read as trust, or trust read as a failure.
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'passed' }, 'trusted'],
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'failed' }, 'rejected'],
    // Why: with no probe URL or no listener the failure proves nothing.
    // Regression: 'rejected', which would hide every warning.
    [{ hasProbeUrl: false, listenerUp: true, outcome: 'failed' }, 'unavailable'],
    [{ hasProbeUrl: true, listenerUp: false, outcome: 'failed' }, 'unavailable'],
    // Why: a check that never finished says nothing about trust; a browser
    // rejects an untrusted certificate at once, so only a fast failure means
    // rejected. Regression: 'rejected', which hides the general notice from a
    // browser that may still trust the root.
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'timed-out' }, 'unavailable'],
  ] as const)('classifies %o as %s', (observed, expected) => {
    expect(classifyProbe(observed)).toBe(expected);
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
    [{ bridgeActive: false, hasReadyUrl: true, outcome: 'passed' }, 'inactive'],
    // Why: only a completed fetch to the new leaf proves this browser trusts it.
    // Regression: a browser that would be stranded is offered the switch.
    [{ bridgeActive: true, hasReadyUrl: true, outcome: 'passed' }, 'ready'],
    [{ bridgeActive: true, hasReadyUrl: true, outcome: 'failed' }, 'not-ready'],
    // Why: with no readiness URL (the page was opened by an address the leaf
    // does not cover) trust cannot be shown, so the switch must stay closed.
    // Regression: 'ready' without a successful fetch.
    [{ bridgeActive: true, hasReadyUrl: false, outcome: 'failed' }, 'not-ready'],
    // Why: a readiness check that never finished proves neither trust nor
    // rejection; after a switch back it told a browser that trusts the new
    // leaf to install it. Regression: 'not-ready' (the orange install banner)
    // or 'ready' (the switch offered without proof).
    [{ bridgeActive: true, hasReadyUrl: true, outcome: 'timed-out' }, 'unknown'],
  ] as const)('classifies %o as %s', (observed, expected) => {
    expect(classifyBridge(observed)).toBe(expected);
  });
});

const PROBES = ['trusted', 'rejected', 'unavailable'] as const;
const BRIDGES = ['inactive', 'ready', 'not-ready', 'unknown'] as const;
const DISMISSED = [false, true] as const;
const EVERY_INPUT = PROBES.flatMap((probe) =>
  BRIDGES.flatMap((bridge) => DISMISSED.map((noticeDismissed) => ({ probe, bridge, noticeDismissed }))),
);

describe('legacy CA banners', () => {
  it.each(EVERY_INPUT)('shows the red warning exactly when the probe proves trust: %o', (input) => {
    // Why: a browser that trusts the old root must always be told, whatever
    // else is on screen and whether or not the notice was dismissed.
    // Regression: the warning missing mid-bridge or after a dismissal, or
    // shown to a browser the probe did not prove trusts the root.
    const { warning } = legacyCaBanners(input);
    expect(warning !== 'none').toBe(input.probe === 'trusted');
  });

  it.each([
    // Why: during the bridge 443 serves the old root's certificate, so
    // removing the root before the switch cuts this browser off; the red
    // warning must say to remove it after. After the bridge it says now.
    // Regression: "remove it now" mid-bridge, or "after the switch" once the
    // switch already happened.
    ['ready', 'danger-bridge'],
    ['not-ready', 'danger-bridge'],
    ['unknown', 'danger-bridge'],
    ['inactive', 'danger'],
  ] as const)('a trusting browser with bridge %s gets the %s warning', (bridge, expected) => {
    expect(legacyCaBanners({ probe: 'trusted', bridge, noticeDismissed: false }).warning).toBe(expected);
  });

  it.each(
    PROBES.flatMap((probe) =>
      DISMISSED.flatMap((noticeDismissed) => [
        [probe, noticeDismissed, 'ready', 'bridge-ready'] as const,
        [probe, noticeDismissed, 'not-ready', 'bridge-install'] as const,
        [probe, noticeDismissed, 'unknown', 'none'] as const,
      ]),
    ),
  )(
    'mid-bridge, probe %s with dismissed=%s and bridge %s shows the %s status banner',
    (probe, noticeDismissed, bridge, expected) => {
      // Why: the green or orange banner carries the next step (install, or
      // switch), so the red warning sits above it and never replaces it.
      // With readiness unknown neither step is proven, so neither shows.
      // Regression: the status banner dropped when the probe proves trust,
      // hidden by a dismissal, or an install or switch banner shown on a
      // readiness check that never finished.
      expect(legacyCaBanners({ probe, bridge, noticeDismissed }).status).toBe(expected);
    },
  );

  it.each([
    // Why: after the bridge the red warning is the whole message for a
    // trusting browser; the orange notice would repeat it below. Regression:
    // a second banner under the red one.
    ['trusted', false, 'none'],
    ['trusted', true, 'none'],
    // Why: a browser that rejected the old root needs nothing. Regression:
    // a notice for a browser that is already clean.
    ['rejected', false, 'none'],
    // Why: without a probe result the general notice is the only warning,
    // and dismissing it is what dismissal is for. Regression: the notice
    // ignoring dismissal, or missing before it.
    ['unavailable', false, 'notice'],
    ['unavailable', true, 'none'],
  ] as const)(
    'after the bridge, probe %s with dismissed=%s shows the %s status banner',
    (probe, noticeDismissed, expected) => {
      expect(legacyCaBanners({ probe, bridge: 'inactive', noticeDismissed }).status).toBe(expected);
    },
  );
});
