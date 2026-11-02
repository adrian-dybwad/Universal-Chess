// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, cleanup } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';

/**
 * Guards which legacy-CA banners the app shows from the board's state and the
 * browser's two trust checks.
 *
 * A browser that trusts the board's old root must always get the red warning.
 * The banner used to skip the trust probe during the bridge and show only the
 * green or orange bridge banner, so a browser that trusted the old root was
 * never told so until after the switch. How a regression manifests: no red
 * alert mid-bridge for a browser the probe reaches, a second red alert after
 * the bridge, or the red alert below the bridge banner.
 *
 * A check that times out proves nothing. After a switch back, the first
 * connections to the check ports sometimes outlasted the timeout, and the
 * banner read that as "this browser does not trust the new certificate" and
 * showed the orange install banner to a browser that trusts it.
 */

const PROBE_URL = 'https://dgt.local:8443/legacy-ca-probe';
const READY_URL = 'https://dgt.local:8444/tls-ready';

const apiFetchMock = vi.fn();
vi.mock('../utils/api', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  getStoredCredentials: () => null,
}));
vi.mock('./LoginDialog', () => ({ LoginDialog: () => null }));

import { LegacyCaBanner } from './LegacyCaBanner';
import { TRUST_CHECK_TIMEOUT_MS } from '../utils/trustCheck';

/**
 * How a trust check's fetch behaves. ``fail`` is a fast rejection (the browser
 * refused the certificate); ``hang`` never answers, so only the check's own
 * timeout ends it; ``hang-once`` hangs on the first attempt and passes after.
 */
type CheckBehaviour = 'pass' | 'fail' | 'hang' | 'hang-once';

type Checks = { bridgeActive: boolean; probe: CheckBehaviour; ready: CheckBehaviour };

const PASSING_RESPONSE = {
  [PROBE_URL]: () => new Response(null, { status: 204 }),
  [READY_URL]: () => new Response(null, { status: 200 }),
} satisfies Record<string, () => Response>;

/** A fetch that settles only when the caller aborts it, as a stalled connection does. */
function hangUntilAborted(signal: AbortSignal | null | undefined): Promise<Response> {
  return new Promise((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
  });
}

function boardState(bridgeActive: boolean) {
  return {
    removed: true,
    common_name: 'mkcert root@DGT-64-ZERO-2W',
    sha256_display: 'AA:BB',
    notice_dismissed: false,
    probe_url: PROBE_URL,
    probe_listening: true,
    bridge_active: bridgeActive,
    bridge_resumable: false,
    ready_url: bridgeActive ? READY_URL : null,
    cleanup_path: '/cert-cleanup',
  };
}

/** Answer the state request and the two trust checks the way ``checks`` describes. */
function arrange(checks: Checks): void {
  apiFetchMock.mockResolvedValue(
    new Response(JSON.stringify(boardState(checks.bridgeActive)), { status: 200 }),
  );
  const behaviours = { [PROBE_URL]: checks.probe, [READY_URL]: checks.ready };
  const attempts = { [PROBE_URL]: 0, [READY_URL]: 0 };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url !== PROBE_URL && url !== READY_URL) throw new Error(`unexpected fetch ${url}`);
      attempts[url] += 1;
      const behaviour = behaviours[url];
      if (behaviour === 'fail') throw new TypeError('Failed to fetch');
      if (behaviour === 'hang' || (behaviour === 'hang-once' && attempts[url] === 1)) {
        return hangUntilAborted(init?.signal);
      }
      return PASSING_RESPONSE[url]();
    }),
  );
}

/** Let every attempt of every check hang to its timeout, then render the outcome. */
async function runChecksPastEveryTimeout(): Promise<void> {
  const ATTEMPTS_PER_CHECK = 2;
  await act(() => vi.advanceTimersByTimeAsync(TRUST_CHECK_TIMEOUT_MS * ATTEMPTS_PER_CHECK));
}

beforeEach(() => {
  apiFetchMock.mockReset();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('LegacyCaBanner', () => {
  it.each([
    ['pass', /switch to the new certificate/i],
    ['fail', /install the new certificate/i],
  ] as const)(
    'mid-bridge (ready=%s), puts the red warning above the bridge banner for a trusting browser',
    async (ready, statusText) => {
      // Why: the exact gap reported, where the bridge banner was the only one.
      // Failure: no alert (the probe was not run mid-bridge), the alert says
      // "Remove it now" (which would cut this browser off before the switch),
      // or the alert comes after the bridge banner.
      arrange({ bridgeActive: true, probe: 'pass', ready });
      render(<LegacyCaBanner />);

      const status = await screen.findByRole('status');
      expect(status).toHaveTextContent(statusText);
      const alerts = screen.getAllByRole('alert');
      expect(alerts).toHaveLength(1);
      expect(alerts[0]).toHaveTextContent(/still trusts the old root certificate "mkcert root@DGT-64-ZERO-2W"/i);
      expect(alerts[0]).toHaveTextContent(/after the board switches/i);
      expect(alerts[0]).not.toHaveTextContent(/remove it now/i);
      expect(alerts[0].compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    },
  );

  it('mid-bridge, shows only the bridge banner for a browser that rejects the old root', async () => {
    // Why: the red warning must follow the probe, not the bridge. Failure: a
    // red alert for a browser that no longer trusts the root.
    arrange({ bridgeActive: true, probe: 'fail', ready: 'pass' });
    render(<LegacyCaBanner />);

    expect(await screen.findByRole('status')).toHaveTextContent(/switch to the new certificate/i);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('after the bridge, shows one red warning and nothing else for a trusting browser', async () => {
    // Why: "not when the other red one is present": the post-switch warning
    // is the only banner. Failure: two alerts, or an orange notice beside it.
    arrange({ bridgeActive: false, probe: 'pass', ready: 'fail' });
    render(<LegacyCaBanner />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/remove it now/i);
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it.each([
    ['readiness', { probe: 'pass', ready: 'hang-once' }],
    ['probe', { probe: 'hang-once', ready: 'pass' }],
  ] as const)(
    'mid-bridge, retries a %s check that timed out and shows the red and green banners',
    async (_check, behaviours) => {
      // Why: the reported switch-back case, where both checks outlasted the
      // timeout once and a refresh then passed. Failure without the retry:
      // the orange install banner in place of green, or no red alert.
      arrange({ bridgeActive: true, ...behaviours });
      render(<LegacyCaBanner />);
      await runChecksPastEveryTimeout();

      expect(screen.getByRole('status')).toHaveTextContent(/switch to the new certificate/i);
      expect(screen.getAllByRole('alert')).toHaveLength(1);
      expect(screen.getByRole('alert')).toHaveTextContent(/after the board switches/i);
    },
  );

  it('mid-bridge, shows no install or switch banner when the readiness check times out twice', async () => {
    // Why: a check that never finished proves neither trust nor rejection,
    // so the banner must not tell this browser to install a certificate it
    // may already trust, nor offer the switch. Failure: the orange "install
    // the new certificate" banner, or the green switch button.
    arrange({ bridgeActive: true, probe: 'pass', ready: 'hang' });
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.queryByText(/install the new certificate/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /switch to the new certificate/i })).not.toBeInTheDocument();
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.getByRole('alert')).toHaveTextContent(/after the board switches/i);
  });

  it('mid-bridge, shows no red warning when the probe times out twice', async () => {
    // Why: only a completed probe proves trust; a stalled one must not be
    // read as trust. Failure: a red alert for a browser the probe never
    // reached, or the green banner missing.
    arrange({ bridgeActive: true, probe: 'hang', ready: 'pass' });
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();

    expect(screen.getByRole('status')).toHaveTextContent(/switch to the new certificate/i);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
