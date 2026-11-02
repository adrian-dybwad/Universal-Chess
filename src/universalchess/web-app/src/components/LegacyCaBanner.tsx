/**
 * Guide browsers through the retirement of the board's old mkcert root.
 *
 * The page fetches a probe served with a certificate signed by the old root;
 * success means this browser still trusts it, and a red warning above any other
 * banner says to remove it. During the bridge the board serves a certificate
 * from its old root on 443, so browsers that trust only that root keep working.
 * The banner then also checks whether this browser trusts the new leaf (served
 * on the readiness port) and offers the switch only where it does.
 */
import { useEffect, useState, type ReactNode } from 'react';
import { apiFetch } from '../utils/api';
import {
  classifyBridge,
  classifyProbe,
  legacyCaBanners,
  type CheckOutcome,
  type StatusBanner,
  type TrustWarning,
} from '../utils/legacyCaProbe';
import { runTrustCheck, type TrustCheckResult } from '../utils/trustCheck';
import { useAuthedAction } from './useAuthedAction';
import './LegacyCaBanner.css';

type LegacyState = {
  removed: boolean;
  common_name: string | null;
  sha256_display: string | null;
  notice_dismissed: boolean;
  probe_url: string | null;
  probe_listening: boolean;
  bridge_active: boolean;
  bridge_resumable: boolean;
  ready_url: string | null;
  cleanup_path: string;
};

type SwitchTarget = 'new' | 'old';
type SwitchPhase = 'idle' | 'switching' | 'stalled';

const SWITCH_POLL_INTERVAL_MS = 1000;
const SWITCH_TIMEOUT_MS = 30000;

const SWITCH_REQUEST = {
  new: {
    path: '/api/tls/legacy/switch',
    confirm:
      'Switch the board to its new certificate? Every phone and computer that does not have ' +
      'the new certificate installed stops connecting until it is installed.',
  },
  old: {
    path: '/api/tls/legacy/switch-back',
    confirm:
      'Switch the board back to the certificate from its old root? Browsers that trust only ' +
      'the new certificate show a warning until the board switches again.',
  },
} satisfies Record<SwitchTarget, { path: string; confirm: string }>;

/** Any answer proves the readiness handshake completed; no-cors hides its status. */
function readinessOutcome(result: TrustCheckResult): CheckOutcome {
  return result.outcome === 'answered' ? 'passed' : result.outcome;
}

/** Only the probe's own 204 proves trust; any other answer came from something else. */
function probeOutcome(result: TrustCheckResult): CheckOutcome {
  if (result.outcome !== 'answered') return result.outcome;
  return result.response.status === 204 ? 'passed' : 'failed';
}

const NOT_RUN: TrustCheckResult = { outcome: 'failed' };

async function loadState(): Promise<LegacyState | null> {
  const resp = await apiFetch('/api/tls/legacy');
  return resp.ok ? ((await resp.json()) as LegacyState) : null;
}

/** Poll until the board serves ``target`` (the oneshot applies the request), or give up. */
async function waitForSwitch(target: SwitchTarget): Promise<boolean> {
  const deadline = Date.now() + SWITCH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => window.setTimeout(resolve, SWITCH_POLL_INTERVAL_MS));
    try {
      const state = await loadState();
      if (state && state.bridge_active === (target === 'old')) return true;
    } catch {
      // The board reloads nginx while switching; a dropped poll is retried.
    }
  }
  return false;
}

type Banners = { warning: TrustWarning; status: StatusBanner };

const NO_BANNERS: Banners = { warning: 'none', status: 'none' };

export function LegacyCaBanner() {
  const [state, setState] = useState<LegacyState | null>(null);
  const [banners, setBanners] = useState<Banners>(NO_BANNERS);
  const [phase, setPhase] = useState<SwitchPhase>('idle');
  const { dialog, onUnauthorized } = useAuthedAction();

  useEffect(() => {
    let cancelled = false;

    (async () => {
      try {
        const data = await loadState();
        if (cancelled || !data || !data.removed) return;

        // no-cors: only whether the handshake completes matters for the
        // readiness check, and its empty 204 carries no CORS headers.
        const [readyResult, probeResult] = await Promise.all([
          data.bridge_active && data.ready_url ? runTrustCheck(data.ready_url, 'no-cors') : NOT_RUN,
          data.probe_url && data.probe_listening ? runTrustCheck(data.probe_url, 'cors') : NOT_RUN,
        ]);
        if (cancelled) return;

        setState(data);
        setBanners(
          legacyCaBanners({
            bridge: classifyBridge({
              bridgeActive: data.bridge_active,
              hasReadyUrl: Boolean(data.ready_url),
              outcome: readinessOutcome(readyResult),
            }),
            probe: classifyProbe({
              hasProbeUrl: Boolean(data.probe_url),
              listenerUp: data.probe_listening,
              outcome: probeOutcome(probeResult),
            }),
            noticeDismissed: data.notice_dismissed,
          }),
        );
      } catch {
        // Banner is best-effort; a failed status fetch must not break the app.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  // Dismissal silences the notice for every visitor, so it needs a login; the
  // notice stays visible until the server accepts it.
  async function dismiss() {
    try {
      const resp = await apiFetch('/api/tls/legacy/dismiss', {
        method: 'POST',
        requiresAuth: true,
      });
      if (resp.status === 401) {
        onUnauthorized(dismiss);
        return;
      }
      if (resp.ok) setBanners((current) => ({ ...current, status: 'none' }));
    } catch {
      // Network failure: leave the notice up so the user can retry.
    }
  }

  // Switching changes the certificate every visitor gets, so it is confirmed
  // and needs a login. The page reloads once the board serves the target, so
  // the next connection uses the certificate the board now serves.
  async function switchTo(target: SwitchTarget, confirmed = false) {
    if (!confirmed && !window.confirm(SWITCH_REQUEST[target].confirm)) return;
    try {
      const resp = await apiFetch(SWITCH_REQUEST[target].path, {
        method: 'POST',
        requiresAuth: true,
      });
      if (resp.status === 401) {
        onUnauthorized(() => switchTo(target, true));
        return;
      }
      if (!resp.ok) {
        setPhase('stalled');
        return;
      }
    } catch {
      setPhase('stalled');
      return;
    }
    setPhase('switching');
    if (await waitForSwitch(target)) {
      window.location.reload();
    } else {
      setPhase('stalled');
    }
  }

  if (state === null || (banners.warning === 'none' && banners.status === 'none')) return dialog;

  const rootLabel = state.common_name
    ? `the old root certificate "${state.common_name}"`
    : 'the old root certificate this board used';
  const cleanupPath = state.cleanup_path || '/cert-cleanup';
  const fingerprintBit = state.sha256_display ? (
    <span className="legacy-ca-banner__fingerprint">
      Fingerprint (SHA-256): <code>{state.sha256_display}</code>
    </span>
  ) : null;
  const phaseBit = {
    idle: null,
    switching: <p className="legacy-ca-banner__status">Switching. The page reloads when the board is done.</p>,
    stalled: (
      <p className="legacy-ca-banner__status">
        The board has not switched within 30 seconds. Reload the page to see which certificate it serves.
      </p>
    ),
  } satisfies Record<SwitchPhase, ReactNode>;
  const switchBackBit = state.bridge_resumable ? (
    <button
      type="button"
      className="legacy-ca-banner__secondary"
      disabled={phase === 'switching'}
      onClick={() => switchTo('old')}
    >
      A device stopped connecting? Switch back
    </button>
  ) : null;

  const harmSentences = (
    <>
      The board deleted that root and its private key when it upgraded. The key was stored only on
      the board, so it could be misused only by someone who had access to the board and copied it
      before then.
    </>
  );

  const warningBody = {
    'danger-bridge': (
      <p>
        <strong>This browser still trusts {rootLabel}.</strong> {harmSentences} Until the board
        switches to its new certificate, it still uses a certificate from that root, so remove the
        root from this browser after the board switches. Removing it before then stops this browser
        reaching the board. <a href={cleanupPath}>How to remove it</a>.{fingerprintBit}
      </p>
    ),
    danger: (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>This browser still trusts {rootLabel}.</strong> {harmSentences} Remove the root
          from this browser so that a copy can never be used to impersonate websites here.{' '}
          <a href={cleanupPath}>Remove it now</a>.{fingerprintBit}
        </p>
        {switchBackBit}
      </div>
    ),
  } satisfies Record<Exclude<TrustWarning, 'none'>, ReactNode>;

  const statusBody = {
    'bridge-ready': (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>This browser trusts the board's new certificate.</strong> It keeps working after
          the board switches. Install the certificate on every other phone and computer that uses
          the board first: each one that does not have it stops connecting at the switch.
        </p>
        <button
          type="button"
          className="legacy-ca-banner__primary"
          disabled={phase === 'switching'}
          onClick={() => switchTo('new')}
        >
          Switch to the new certificate
        </button>
      </div>
    ),
    'bridge-install': (
      <p>
        <strong>This board is moving to a new certificate.</strong> Until it switches, it keeps
        using a certificate from its old root so that this browser keeps working. Install the new
        certificate on this device: <a href="/ca-install">Install the new certificate</a>.
      </p>
    ),
    notice: (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>This board used to have {rootLabel}.</strong> If you installed it on any phone or
          computer, remove it there. <a href={cleanupPath}>How to remove it</a>.{fingerprintBit}
        </p>
        <button type="button" className="legacy-ca-banner__secondary" onClick={dismiss}>
          Dismiss
        </button>
        {switchBackBit}
      </div>
    ),
  } satisfies Record<Exclude<StatusBanner, 'none'>, ReactNode>;

  // The switch progress follows the controls: in the status banner when there
  // is one, otherwise in the warning, which then holds "Switch back".
  const phaseInStatus = banners.status !== 'none';

  return (
    <>
      {dialog}
      {banners.warning !== 'none' && (
        <div className={`legacy-ca-banner legacy-ca-banner--${banners.warning}`} role="alert">
          {warningBody[banners.warning]}
          {!phaseInStatus && phaseBit[phase]}
        </div>
      )}
      {banners.status !== 'none' && (
        <div className={`legacy-ca-banner legacy-ca-banner--${banners.status}`} role="status">
          {statusBody[banners.status]}
          {phaseBit[phase]}
        </div>
      )}
    </>
  );
}
