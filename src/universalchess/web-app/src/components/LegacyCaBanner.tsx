/**
 * One banner that guides this browser to the board's new certificate.
 *
 * The page runs two trust checks: a probe served with a certificate signed by
 * the board's old mkcert root (:8443), and a readiness check served with the
 * new leaf (:8444). With whether the board still serves the old root's
 * certificate on 443 (the bridge), they pick one case; see
 * ``certificateBanner`` for the table.
 */
import { useEffect, useState, type ReactNode } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { apiFetch } from '../utils/api';
import {
  certificateBanner,
  classifyNewLeaf,
  classifyProbe,
  type CertificateBanner,
  type CheckOutcome,
} from '../utils/legacyCaProbe';
import { runTrustCheck, type TrustCheckResult } from '../utils/trustCheck';
import { waitForServed, type ServedCertificate, type SwitchTarget } from '../utils/tlsSwitch';
import { useAuthedAction } from './useAuthedAction';
import './LegacyCaBanner.css';

type LegacyState = {
  removed: boolean;
  common_name: string | null;
  probe_url: string | null;
  probe_listening: boolean;
  bridge_active: boolean;
  bridge_resumable: boolean;
  ready_url: string | null;
  cleanup_path: string;
};

type SwitchPhase = 'idle' | 'switching' | 'stalled';

/** Dismissing the install banner concerns only this browser, so it is kept here. */
const INSTALL_DISMISSED_KEY = 'universalChess.certificateInstallDismissed';

const SWITCH_REQUEST = {
  new: { path: '/api/tls/legacy/switch', confirmKey: 'certificateBanner.confirm.switchNew' },
  old: { path: '/api/tls/legacy/switch-back', confirmKey: 'certificateBanner.confirm.switchOld' },
} satisfies Record<SwitchTarget, { path: string; confirmKey: string }>;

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

async function readServing(): Promise<ServedCertificate | null> {
  const resp = await apiFetch('/api/tls/served');
  return resp.ok ? ((await resp.json()) as { serving: ServedCertificate }).serving : null;
}

function installDismissed(): boolean {
  return window.localStorage.getItem(INSTALL_DISMISSED_KEY) === 'true';
}

export function LegacyCaBanner() {
  const { t } = useTranslation();
  const [state, setState] = useState<LegacyState | null>(null);
  const [banner, setBanner] = useState<CertificateBanner>('none');
  const [phase, setPhase] = useState<SwitchPhase>('idle');
  const { dialog, onUnauthorized } = useAuthedAction();

  useEffect(() => {
    let cancelled = false;

    (async () => {
      try {
        const data = await loadState();
        if (cancelled || !data) return;

        // no-cors: only whether the handshake completes matters for the
        // readiness check, and its empty 204 carries no CORS headers.
        const [readyResult, probeResult] = await Promise.all([
          data.ready_url ? runTrustCheck(data.ready_url, 'no-cors') : NOT_RUN,
          data.probe_url && data.probe_listening ? runTrustCheck(data.probe_url, 'cors') : NOT_RUN,
        ]);
        if (cancelled) return;

        const chosen = certificateBanner({
          oldRoot: classifyProbe({
            hasProbeUrl: Boolean(data.probe_url),
            listenerUp: data.probe_listening,
            outcome: probeOutcome(probeResult),
          }),
          newLeaf: classifyNewLeaf({ hasReadyUrl: Boolean(data.ready_url), outcome: readinessOutcome(readyResult) }),
          bridgeActive: data.bridge_active,
        });
        setState(data);
        setBanner(chosen === 'install' && installDismissed() ? 'none' : chosen);
      } catch {
        // Banner is best-effort; a failed status fetch must not break the app.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  function dismissInstall() {
    window.localStorage.setItem(INSTALL_DISMISSED_KEY, 'true');
    setBanner('none');
  }

  // Switching changes the certificate every visitor gets, so it is confirmed
  // and needs a login. The page reloads once the board serves the target, so
  // the next connection uses the certificate the board now serves.
  async function switchTo(target: SwitchTarget, confirmed = false) {
    if (!confirmed && !window.confirm(t(SWITCH_REQUEST[target].confirmKey))) return;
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
    if (await waitForServed(target, readServing)) {
      window.location.reload();
    } else {
      setPhase('stalled');
    }
  }

  if (state === null || banner === 'none') return dialog;

  // The install page is served over plain HTTP, the only page a browser
  // that does not trust the board's certificate can open.
  const installAddress = `http://${window.location.hostname}`;
  const installUrl = `${installAddress}/`;
  // The name is what the user looks for in the certificate list. The
  // fingerprint is on the removal page, where that list is open beside it.
  const previousCertificate = state.common_name
    ? t('certificateBanner.removeOld.previousNamed', { name: state.common_name })
    : t('certificateBanner.removeOld.previousUnnamed');
  const phaseBit = {
    idle: null,
    switching: <p className="legacy-ca-banner__status">{t('certificateBanner.phase.switching')}</p>,
    stalled: <p className="legacy-ca-banner__status">{t('certificateBanner.phase.stalled')}</p>,
  } satisfies Record<SwitchPhase, ReactNode>;

  const body = {
    install: (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>{t('certificateBanner.install.title')}</strong> {t('certificateBanner.install.body')}
        </p>
        <div className="legacy-ca-banner__actions">
          <a className="legacy-ca-banner__action" href={installUrl}>
            {t('certificateBanner.install.action')}
          </a>
          <button type="button" className="legacy-ca-banner__secondary" onClick={dismissInstall}>
            {t('certificateBanner.install.dismiss')}
          </button>
        </div>
      </div>
    ),
    migrate: (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>{t('certificateBanner.migrate.title')}</strong> {t('certificateBanner.migrate.body')}
        </p>
        <a className="legacy-ca-banner__action" href={installUrl}>
          {t('certificateBanner.migrate.action')}
        </a>
      </div>
    ),
    'ready-to-switch': (
      <div className="legacy-ca-banner__row">
        <p>
          <strong>{t('certificateBanner.ready.title')}</strong>{' '}
          <Trans
            i18nKey="certificateBanner.ready.body"
            values={{ address: installAddress }}
            components={[<a key="install" className="legacy-ca-banner__address" href={installUrl} />]}
          />
        </p>
        <button
          type="button"
          className="legacy-ca-banner__action"
          disabled={phase === 'switching'}
          onClick={() => switchTo('new')}
        >
          {t('certificateBanner.ready.action')}
        </button>
      </div>
    ),
    'remove-old': (
      <>
        <div className="legacy-ca-banner__row">
          <p>
            <strong>{t('certificateBanner.removeOld.title')}</strong> {previousCertificate}{' '}
            {t('certificateBanner.removeOld.risk')}
          </p>
          <a className="legacy-ca-banner__action" href={state.cleanup_path || '/cert-cleanup'}>
            {t('certificateBanner.removeOld.action')}
          </a>
        </div>
        {state.bridge_resumable && (
          <p className="legacy-ca-banner__aside">
            <button
              type="button"
              className="legacy-ca-banner__link"
              disabled={phase === 'switching'}
              onClick={() => switchTo('old')}
            >
              {t('certificateBanner.removeOld.switchBack')}
            </button>
          </p>
        )}
      </>
    ),
  } satisfies Record<Exclude<CertificateBanner, 'none'>, ReactNode>;

  return (
    <>
      {dialog}
      <div
        className={`legacy-ca-banner legacy-ca-banner--${banner}`}
        role={banner === 'remove-old' ? 'alert' : 'status'}
      >
        {body[banner]}
        {phaseBit[phase]}
      </div>
    </>
  );
}
