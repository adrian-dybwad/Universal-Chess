/**
 * Pure classification for the certificate banner.
 *
 * Why: a failed fetch is ambiguous (TLS rejected vs nothing listening), and a
 * check that timed out proves nothing. Reading either as "rejected" tells a
 * browser to install a certificate it may already trust; reading it as
 * "trusted" hides a warning that applies.
 */
import { describe, expect, it } from 'vitest';
import { certificateBanner, classifyNewLeaf, classifyProbe } from './legacyCaProbe';

describe('old-root probe classification', () => {
  it.each([
    // Why: only a listener that is up and a completed fetch prove trust.
    // Regression: a failure read as trust, or trust read as a failure.
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'passed' }, 'trusted'],
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'failed' }, 'rejected'],
    // Why: with no probe URL or no listener the failure proves nothing.
    // Regression: 'rejected'.
    [{ hasProbeUrl: false, listenerUp: true, outcome: 'failed' }, 'unavailable'],
    [{ hasProbeUrl: true, listenerUp: false, outcome: 'failed' }, 'unavailable'],
    // Why: a browser rejects an untrusted certificate at once, so only a fast
    // failure means rejected. Regression: 'rejected'.
    [{ hasProbeUrl: true, listenerUp: true, outcome: 'timed-out' }, 'unavailable'],
  ] as const)('classifies %o as %s', (observed, expected) => {
    expect(classifyProbe(observed)).toBe(expected);
  });
});

describe('new-certificate check classification', () => {
  it.each([
    // Why: only a completed fetch to the new leaf on :8444 proves trust.
    // Regression: a browser that would be stranded is offered the switch.
    [{ hasReadyUrl: true, outcome: 'passed' }, 'trusted'],
    [{ hasReadyUrl: true, outcome: 'failed' }, 'rejected'],
    // Why: with no URL (the page was opened by an address the leaf does not
    // cover) nothing was checked; after a switch back a timed-out check told a
    // browser that trusts the leaf to install it. Regression: 'rejected' (an
    // install banner) or 'trusted' (the switch offered without proof).
    [{ hasReadyUrl: false, outcome: 'failed' }, 'unknown'],
    [{ hasReadyUrl: true, outcome: 'timed-out' }, 'unknown'],
  ] as const)('classifies %o as %s', (observed, expected) => {
    expect(classifyNewLeaf(observed)).toBe(expected);
  });
});

const OLD_ROOT = ['trusted', 'rejected', 'unavailable'] as const;
const NEW_LEAF = ['trusted', 'rejected', 'unknown'] as const;
const BRIDGE = [true, false] as const;

/**
 * The whole table, written out so each row reads as the case it is.
 * ``bridgeActive`` true means the board still serves the old root's
 * certificate on 443; false means it has switched to the new one.
 */
const EXPECTED = [
  // 1. Trusts neither: install the certificate (dismissable). An unproven old
  //    root changes nothing, because the step is the same.
  ['rejected', 'rejected', true, 'install'],
  ['rejected', 'rejected', false, 'install'],
  ['unavailable', 'rejected', true, 'install'],
  ['unavailable', 'rejected', false, 'install'],
  // 2. Old root only: migrate to the new certificate, before or after the switch.
  ['trusted', 'rejected', true, 'migrate'],
  ['trusted', 'rejected', false, 'migrate'],
  // 3. Ready while the board still serves the old certificate: offer the switch.
  ['trusted', 'trusted', true, 'ready-to-switch'],
  ['rejected', 'trusted', true, 'ready-to-switch'],
  ['unavailable', 'trusted', true, 'ready-to-switch'],
  // 4. Switched, and this browser still trusts the old root: remove it.
  ['trusted', 'trusted', false, 'remove-old'],
  ['trusted', 'unknown', false, 'remove-old'],
  // Nothing to do: only the new certificate after the switch.
  ['rejected', 'trusted', false, 'none'],
  ['unavailable', 'trusted', false, 'none'],
  // Nothing proven: a new-certificate check that did not finish neither
  // offers the switch nor asks for an install.
  ['trusted', 'unknown', true, 'none'],
  ['rejected', 'unknown', true, 'none'],
  ['unavailable', 'unknown', true, 'none'],
  ['rejected', 'unknown', false, 'none'],
  ['unavailable', 'unknown', false, 'none'],
] as const;

describe('certificate banner', () => {
  it('covers every combination of inputs exactly once', () => {
    // Why: a combination missing from the table is a state nobody decided.
    // Regression: the table loses or duplicates a row.
    const keys = EXPECTED.map(([oldRoot, newLeaf, bridgeActive]) => `${oldRoot}/${newLeaf}/${bridgeActive}`);
    expect(new Set(keys).size).toBe(OLD_ROOT.length * NEW_LEAF.length * BRIDGE.length);
    expect(keys).toHaveLength(OLD_ROOT.length * NEW_LEAF.length * BRIDGE.length);
  });

  it.each(EXPECTED)('old root %s, new certificate %s, bridge %s shows %s', (oldRoot, newLeaf, bridgeActive, expected) => {
    // Why: the four cases the owner specified, in this order of precedence.
    // Regression: the wrong banner, e.g. "remove the old root" to a browser
    // with no new certificate, which would leave it with neither, or the
    // switch offered to a browser that would be cut off by it.
    expect(certificateBanner({ oldRoot, newLeaf, bridgeActive })).toBe(expected);
  });
});
