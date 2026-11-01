// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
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

type Checks = { bridgeActive: boolean; probeTrusted: boolean; ready: boolean };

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
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === PROBE_URL) {
        if (checks.probeTrusted) return new Response(null, { status: 204 });
        throw new TypeError('Failed to fetch');
      }
      if (url === READY_URL) {
        if (checks.ready) return new Response(null, { status: 200 });
        throw new TypeError('Failed to fetch');
      }
      throw new Error(`unexpected fetch ${url}`);
    }),
  );
}

beforeEach(() => {
  apiFetchMock.mockReset();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('LegacyCaBanner', () => {
  it.each([
    [true, /switch to the new certificate/i],
    [false, /install the new certificate/i],
  ])(
    'mid-bridge (ready=%s), puts the red warning above the bridge banner for a trusting browser',
    async (ready, statusText) => {
      // Why: the exact gap reported, where the bridge banner was the only one.
      // Failure: no alert (the probe was not run mid-bridge), the alert says
      // "Remove it now" (which would cut this browser off before the switch),
      // or the alert comes after the bridge banner.
      arrange({ bridgeActive: true, probeTrusted: true, ready });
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
    arrange({ bridgeActive: true, probeTrusted: false, ready: true });
    render(<LegacyCaBanner />);

    expect(await screen.findByRole('status')).toHaveTextContent(/switch to the new certificate/i);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('after the bridge, shows one red warning and nothing else for a trusting browser', async () => {
    // Why: "not when the other red one is present": the post-switch warning
    // is the only banner. Failure: two alerts, or an orange notice beside it.
    arrange({ bridgeActive: false, probeTrusted: true, ready: false });
    render(<LegacyCaBanner />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/remove it now/i);
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
