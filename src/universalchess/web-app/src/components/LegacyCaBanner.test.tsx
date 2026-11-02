// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen, cleanup } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';

/**
 * Guards which certificate banner the app shows, from the board's state and
 * the browser's two trust checks: the old root (probe on :8443) and the new
 * certificate (readiness check on :8444).
 *
 * One banner at a time, for one of four cases:
 *   1. trusts neither: install the certificate (dismissable, this browser);
 *   2. old root only: migrate to the new certificate (orange);
 *   3. both, board still on the old certificate: ready to switch (green);
 *   4. switched, old root still trusted: remove it (red), with a
 *      "not recommended" way back.
 *
 * A check that times out proves nothing: after a switch back, the first
 * connections to the check ports sometimes outlasted the timeout, and the
 * banner told a browser that trusts the new certificate to install it.
 *
 * After a switch the page must reload only once 443 presents the target
 * certificate; reloading on the record change raced nginx's reload.
 */

const PROBE_URL = 'https://dgt.local:8443/legacy-ca-probe';
const READY_URL = 'https://dgt.local:8444/tls-ready';
const HTTP_INDEX = `http://${window.location.hostname}/`;

const apiFetchMock = vi.fn();
vi.mock('../utils/api', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  getStoredCredentials: () => null,
}));
vi.mock('./LoginDialog', () => ({ LoginDialog: () => null }));

import i18n from '../i18n';
import { LegacyCaBanner } from './LegacyCaBanner';
import { TRUST_CHECK_TIMEOUT_MS } from '../utils/trustCheck';
import { SWITCH_POLL_INTERVAL_MS } from '../utils/tlsSwitch';

/**
 * How a trust check's fetch behaves. ``fail`` is a fast rejection (the browser
 * refused the certificate); ``hang`` never answers, so only the check's own
 * timeout ends it; ``hang-once`` hangs on the first attempt and passes after.
 */
type CheckBehaviour = 'pass' | 'fail' | 'hang' | 'hang-once';

type Board = { bridgeActive: boolean; hadOldRoot?: boolean; bridgeResumable?: boolean };
type Checks = Board & { probe: CheckBehaviour; ready: CheckBehaviour };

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

/** ``/api/tls/legacy`` for a board; a board that never had the old root has no probe. */
function boardState({ bridgeActive, hadOldRoot = true, bridgeResumable = !bridgeActive }: Board) {
  return {
    removed: hadOldRoot,
    common_name: hadOldRoot ? 'mkcert root@DGT-64-ZERO-2W' : null,
    sha256_display: hadOldRoot ? 'AA:BB' : null,
    probe_url: hadOldRoot ? PROBE_URL : null,
    probe_listening: hadOldRoot,
    bridge_active: bridgeActive,
    bridge_resumable: hadOldRoot && bridgeResumable,
    ready_url: READY_URL,
    cleanup_path: '/cert-cleanup',
  };
}

/** Answer the state request and the two trust checks the way ``checks`` describes. */
function arrange(checks: Checks): void {
  apiFetchMock.mockResolvedValue(new Response(JSON.stringify(boardState(checks)), { status: 200 }));
  stubTrustChecks(checks);
}

/** Make the probe and readiness fetches behave as ``checks`` describes. */
function stubTrustChecks(checks: Pick<Checks, 'probe' | 'ready'>): void {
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

/** Every banner on screen; the four cases use ``alert`` (red) or ``status``. */
function banners(): HTMLElement[] {
  return [...screen.queryAllByRole('alert'), ...screen.queryAllByRole('status')];
}

beforeEach(() => {
  apiFetchMock.mockReset();
  window.localStorage.clear();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('LegacyCaBanner', () => {
  it.each([
    ['an upgraded board', { hadOldRoot: true }],
    ['a board that never had the old root', { hadOldRoot: false }],
  ] as const)('on %s, tells a browser that trusts neither to install the certificate', async (_board, board) => {
    // Why: case 1. Fresh boards included, because the browser's situation is
    // the same. Failure: no banner, a red one, or an install link that is
    // not the board's plain-HTTP index, the only page such a browser can open.
    arrange({ bridgeActive: false, ...board, probe: 'fail', ready: 'fail' });
    render(<LegacyCaBanner />);

    const banner = await screen.findByRole('status');
    expect(banner).toHaveTextContent(/does not trust the board's certificate/i);
    expect(screen.getByRole('link', { name: /install the certificate/i })).toHaveAttribute('href', HTTP_INDEX);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps the install banner dismissed in this browser', async () => {
    // Why: case 1 is dismissable, and the choice concerns only this browser,
    // so it needs no login and must hold across reloads. Failure: the banner
    // stays after Dismiss, or returns on the next page load.
    arrange({ bridgeActive: false, probe: 'fail', ready: 'fail' });
    render(<LegacyCaBanner />);
    fireEvent.click(await screen.findByRole('button', { name: /dismiss/i }));
    expect(banners()).toHaveLength(0);

    cleanup();
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();
    expect(banners()).toHaveLength(0);
    expect(apiFetchMock).not.toHaveBeenCalledWith('/api/tls/legacy/dismiss', expect.anything());
  });

  it.each([true, false])('tells a browser with only the old root to migrate (bridge active: %s)', async (bridgeActive) => {
    // Why: case 2, before and after the switch. Failure: the red "remove"
    // warning, which would leave this browser with no trusted certificate, or
    // an install link that is not the plain-HTTP index.
    arrange({ bridgeActive, probe: 'pass', ready: 'fail' });
    render(<LegacyCaBanner />);

    const banner = await screen.findByRole('status');
    expect(banner).toHaveClass('legacy-ca-banner--migrate');
    expect(screen.getByRole('link', { name: /install the new certificate/i })).toHaveAttribute('href', HTTP_INDEX);
    expect(banner).not.toHaveTextContent(/dismiss/i);
    expect(banners()).toHaveLength(1);
  });

  it('offers the switch to a browser that trusts both while the board is on the old certificate', async () => {
    // Why: case 3. Failure: no switch button, or the red "remove" warning
    // during the bridge, where removing the root cuts this browser off.
    arrange({ bridgeActive: true, probe: 'pass', ready: 'pass' });
    render(<LegacyCaBanner />);

    const banner = await screen.findByRole('status');
    expect(banner).toHaveClass('legacy-ca-banner--ready-to-switch');
    const installAddress = `http://${window.location.hostname}`;
    expect(banner).toHaveTextContent(
      `This browser trusts the new certificate. After the board switches, browsers without the new ` +
        `certificate will be unable to connect until it is installed from ${installAddress}.`,
    );
    const installLink = screen.getByRole('link', { name: installAddress });
    expect(installLink).toHaveAttribute('href', HTTP_INDEX);
    expect(installLink).toHaveClass('legacy-ca-banner__address');
    expect(screen.getByRole('button', { name: /switch to the new certificate/i })).toBeInTheDocument();
    expect(banners()).toHaveLength(1);
  });

  it('after the switch, tells a browser that still trusts the old root to remove it', async () => {
    // Why: case 4. The way back stays available but is marked not
    // recommended. Failure: no red alert, a link that is not the removal
    // instructions, the way back missing or unmarked, or a second banner.
    arrange({ bridgeActive: false, probe: 'pass', ready: 'pass' });
    render(<LegacyCaBanner />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/remove an old certificate from this device/i);
    expect(alert).toHaveTextContent(/"mkcert root@DGT-64-ZERO-2W"/);
    // Why: without it, a reader can ask why the device matters once the board
    // no longer has the certificate. Failure: the deletion fact is gone.
    expect(alert).toHaveTextContent(
      'The update deleted it and its key from the board, but this device still trusts it, so anyone ' +
        'who copied it from the board beforehand could use it to make fake websites look genuine on this device.',
    );
    expect(alert).not.toHaveTextContent(/AA:BB|fingerprint|private key|root certificate/i);
    expect(screen.getByRole('link', { name: /^remove it$/i })).toHaveAttribute('href', '/cert-cleanup');
    expect(alert).toContainElement(
      screen.getByRole('button', { name: /switch back to the old certificate \(not recommended\)/i }),
    );
    expect(banners()).toHaveLength(1);
  });

  describe('in the board language', () => {
    afterEach(async () => {
      await i18n.changeLanguage('en');
    });

    it.each([
      [
        'install',
        { bridgeActive: false, probe: 'fail', ready: 'fail' },
        'Dieser Browser vertraut dem Zertifikat des Bretts nicht.',
        'Zertifikat installieren',
      ],
      [
        'migrate',
        { bridgeActive: true, probe: 'pass', ready: 'fail' },
        'Installieren Sie das neue Zertifikat des Bretts.',
        'Neues Zertifikat installieren',
      ],
      [
        'ready-to-switch',
        { bridgeActive: true, probe: 'pass', ready: 'pass' },
        'Dieser Browser vertraut dem neuen Zertifikat.',
        'Auf das neue Zertifikat umstellen',
      ],
      [
        'remove-old',
        { bridgeActive: false, probe: 'pass', ready: 'pass' },
        'Entfernen Sie ein altes Zertifikat von diesem Gerät.',
        'Entfernen',
      ],
    ] as const)('renders the %s banner in German', async (variant, checks, title, action) => {
      // Why: the banner was written in English only, so a board set to any
      // other language showed its most security-relevant message untranslated.
      // Failure: the German title or action is missing, or the English title
      // of the same banner still shows.
      await i18n.changeLanguage('de');
      arrange(checks);
      render(<LegacyCaBanner />);

      const banner = await screen.findByRole(variant === 'remove-old' ? 'alert' : 'status');
      expect(banner).toHaveClass(`legacy-ca-banner--${variant}`);
      expect(banner.querySelector('strong')).toHaveTextContent(title);
      expect(screen.getByRole(variant === 'ready-to-switch' ? 'button' : 'link', { name: action })).toBeInTheDocument();
      expect(banner).not.toHaveTextContent(/certificate|browser does not trust/i);
    });
  });

  it('shows nothing to a browser that trusts only the new certificate after the switch', async () => {
    // Why: the finished state. Failure: any banner.
    arrange({ bridgeActive: false, probe: 'fail', ready: 'pass' });
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();

    expect(banners()).toHaveLength(0);
  });

  it.each([
    ['new-certificate', { probe: 'pass', ready: 'hang-once' }],
    ['old-root', { probe: 'hang-once', ready: 'pass' }],
  ] as const)('retries a %s check that timed out once', async (_check, behaviours) => {
    // Why: the reported switch-back case, where both checks outlasted the
    // timeout once and a refresh then passed. Failure without the retry: the
    // switch banner missing, or an install banner in its place.
    arrange({ bridgeActive: true, ...behaviours });
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();

    expect(screen.getByRole('button', { name: /switch to the new certificate/i })).toBeInTheDocument();
    expect(banners()).toHaveLength(1);
  });

  it('shows nothing when the new-certificate check times out twice', async () => {
    // Why: a check that never finished proves neither trust nor rejection,
    // so neither the switch nor an install is justified. Failure: any banner.
    arrange({ bridgeActive: true, probe: 'pass', ready: 'hang' });
    render(<LegacyCaBanner />);
    await runChecksPastEveryTimeout();

    expect(banners()).toHaveLength(0);
  });

  it.each([
    {
      target: 'new',
      startsBridged: true,
      button: /switch to the new certificate/i,
      before: 'probe',
      after: 'leaf',
    },
    {
      target: 'old',
      startsBridged: false,
      button: /switch back to the old certificate/i,
      before: 'leaf',
      after: 'probe',
    },
  ] as const)(
    'switching to the $target certificate reloads only once 443 presents it',
    async ({ startsBridged, button, before, after }) => {
      // Why: the page reloaded as soon as the board's record changed, about
      // half a second before nginx served the new certificate, so the
      // reloaded page could still get the old one. Failure: reload() runs
      // while /api/tls/served still names the certificate being left, or
      // never runs once it names the target.
      const POLLS_BEFORE_NGINX_RELOADS = 1;
      let switched = false;
      let servedPolls = 0;
      apiFetchMock.mockImplementation(async (path: string) => {
        if (path === '/api/tls/legacy') {
          const bridgeActive = switched ? !startsBridged : startsBridged;
          return new Response(JSON.stringify(boardState({ bridgeActive })), { status: 200 });
        }
        if (path === '/api/tls/legacy/switch' || path === '/api/tls/legacy/switch-back') {
          switched = true;
          return new Response(JSON.stringify({ success: true }), { status: 202 });
        }
        if (path === '/api/tls/served') {
          servedPolls += 1;
          const serving = servedPolls > POLLS_BEFORE_NGINX_RELOADS ? after : before;
          return new Response(JSON.stringify({ serving }), { status: 200 });
        }
        throw new Error(`unexpected apiFetch ${path}`);
      });
      stubTrustChecks({ probe: 'pass', ready: 'pass' });
      const reload = vi.fn();
      vi.stubGlobal('location', { reload, hostname: window.location.hostname });
      vi.stubGlobal('confirm', () => true);

      render(<LegacyCaBanner />);
      fireEvent.click(await screen.findByRole('button', { name: button }));

      await act(() => vi.advanceTimersByTimeAsync(SWITCH_POLL_INTERVAL_MS * POLLS_BEFORE_NGINX_RELOADS));
      expect(reload).not.toHaveBeenCalled();

      await act(() => vi.advanceTimersByTimeAsync(SWITCH_POLL_INTERVAL_MS));
      expect(reload).toHaveBeenCalledTimes(1);
    },
  );
});
