/**
 * Pure probe classification for the legacy-CA warning banner.
 *
 * Why: a failed fetch is ambiguous (TLS rejected vs nothing listening). Treating
 * "unavailable" as "CA removed" would hide the danger banner while the old root
 * was still trusted; treating every failure as danger would nag forever when
 * the probe listener is down.
 */
import { describe, expect, it } from 'vitest';
import { bannerVariant, classifyProbe } from './legacyCaProbe';

describe('LegacyCaBanner probe classification', () => {
  it('reports trusted only when the probe listener is up and the fetch succeeds', () => {
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: true, fetchOk: true }),
    ).toBe('trusted');
    expect(bannerVariant('trusted', true)).toBe('danger');
    expect(bannerVariant('trusted', false)).toBe('danger');
  });

  it('reports rejected when the listener is up but the fetch fails', () => {
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: true, fetchOk: false }),
    ).toBe('rejected');
    expect(bannerVariant('rejected', false)).toBe('none');
  });

  it('reports unavailable when there is no probe URL or listener', () => {
    expect(
      classifyProbe({ hasProbeUrl: false, listenerUp: true, fetchOk: false }),
    ).toBe('unavailable');
    expect(
      classifyProbe({ hasProbeUrl: true, listenerUp: false, fetchOk: false }),
    ).toBe('unavailable');
    expect(bannerVariant('unavailable', false)).toBe('notice');
    expect(bannerVariant('unavailable', true)).toBe('none');
  });
});
