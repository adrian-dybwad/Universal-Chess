/**
 * Warn when this browser still trusts (or may trust) a retired Universal Chess CA.
 *
 * The board used to ship an on-device CA. Clients that installed it must remove
 * it: that root can vouch for any website. The page fetches a probe endpoint
 * served with a cert signed by the old root; success means the CA is still trusted.
 */
import { useEffect, useState } from 'react';
import { apiFetch } from '../utils/api';
import { bannerVariant, classifyProbe, type LegacyCaBannerVariant } from '../utils/legacyCaProbe';
import { useAuthedAction } from './useAuthedAction';
import './LegacyCaBanner.css';

type LegacyState = {
  removed: boolean;
  common_name: string | null;
  sha256_display: string | null;
  notice_dismissed: boolean;
  probe_url: string | null;
  probe_listening: boolean;
  cleanup_path: string;
};

async function probeFetchOk(url: string): Promise<boolean> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 5000);
  try {
    const resp = await fetch(url, {
      mode: 'cors',
      cache: 'no-store',
      credentials: 'omit',
      signal: controller.signal,
    });
    return resp.status === 204;
  } catch {
    return false;
  } finally {
    window.clearTimeout(timer);
  }
}

export function LegacyCaBanner() {
  const [variant, setVariant] = useState<LegacyCaBannerVariant>('none');
  const [cleanupPath, setCleanupPath] = useState('/cert-cleanup');
  const [rootLabel, setRootLabel] = useState('the old root certificate this board used');
  const [fingerprint, setFingerprint] = useState<string | null>(null);
  const { dialog, onUnauthorized } = useAuthedAction();

  useEffect(() => {
    let cancelled = false;

    (async () => {
      try {
        const resp = await apiFetch('/api/tls/legacy');
        if (!resp.ok) return;
        const data = (await resp.json()) as LegacyState;
        if (cancelled || !data.removed) return;
        setCleanupPath(data.cleanup_path || '/cert-cleanup');
        setRootLabel(
          data.common_name
            ? `the old root certificate "${data.common_name}"`
            : 'the old root certificate this board used',
        );
        setFingerprint(data.sha256_display);

        const fetchOk =
          data.probe_url && data.probe_listening
            ? await probeFetchOk(data.probe_url)
            : false;
        if (cancelled) return;
        setVariant(
          bannerVariant(
            classifyProbe({
              hasProbeUrl: Boolean(data.probe_url),
              listenerUp: data.probe_listening,
              fetchOk,
            }),
            data.notice_dismissed,
          ),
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
      if (resp.ok) setVariant('none');
    } catch {
      // Network failure: leave the notice up so the user can retry.
    }
  }

  if (variant === 'none') return dialog;

  const fingerprintBit = fingerprint ? (
    <span className="legacy-ca-banner__fingerprint">
      Fingerprint (SHA-256): <code>{fingerprint}</code>
    </span>
  ) : null;

  return (
    <>
      {dialog}
      <div className={`legacy-ca-banner legacy-ca-banner--${variant}`} role="alert">
        {variant === 'danger' ? (
          <p>
            <strong>This browser still trusts {rootLabel}.</strong> The board
            deleted that root and its private key when it upgraded. The key was
            stored only on the board, so it could be misused only by someone who
            had access to the board and copied it before then. Remove the root
            from this browser so that a copy can never be used to impersonate
            websites here. <a href={cleanupPath}>Remove it now</a>.
            {fingerprintBit}
          </p>
        ) : (
          <div className="legacy-ca-banner__notice">
            <p>
              <strong>This board used to have {rootLabel}.</strong> If you
              installed it on any phone or computer, remove it there.{' '}
              <a href={cleanupPath}>How to remove it</a>.
              {fingerprintBit}
            </p>
            <button type="button" className="legacy-ca-banner__dismiss" onClick={dismiss}>
              Dismiss
            </button>
          </div>
        )}
      </div>
    </>
  );
}