import { Fragment, useCallback, useEffect, useState } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { Button, Card, CardHeader, FormRow, Input } from './ui';
import { useLoginRetry } from './useLoginRetry';
import { apiFetch, buildApiUrl, getApiUrl } from '../utils/api';
import { certificateSetupUrl } from '../utils/certificateSetup';

/** GET /api/tls/certificate. */
interface CertificateStatus {
  hostname: string;
  names: string[];
  sha256_display: string | null;
  not_after: string | null;
  router_suffix: string;
  suggested_router_suffix: string;
  bridge_active: boolean;
}

/**
 * The response as a CertificateStatus, or null when it is not one.
 *
 * A board on older firmware, or a proxy in front of it, can answer 200 with a
 * body that is not this endpoint's; reading fields off it crashed the System tab.
 */
function parseCertificateStatus(value: unknown): CertificateStatus | null {
  if (typeof value !== 'object' || value === null) return null;
  const v = value as Record<string, unknown>;
  const isNullableString = (field: unknown) => field === null || typeof field === 'string';
  const valid =
    typeof v.hostname === 'string' &&
    Array.isArray(v.names) &&
    v.names.every((name) => typeof name === 'string') &&
    isNullableString(v.sha256_display) &&
    isNullableString(v.not_after) &&
    typeof v.router_suffix === 'string' &&
    typeof v.suggested_router_suffix === 'string' &&
    typeof v.bridge_active === 'boolean';
  return valid ? (v as unknown as CertificateStatus) : null;
}

/**
 * A colon-separated fingerprint whose lines may break only after a colon.
 *
 * ``word-break: break-all`` split it anywhere and left a lone final character
 * on a line. ``<wbr>`` copies as nothing, unlike a zero-width space, so a
 * pasted fingerprint still compares equal; ``text-wrap: balance`` evens the
 * lines. Each byte is keyed by the fingerprint up to and including it.
 */
function Fingerprint({ display }: { display: string }) {
  const bytes: { prefix: string; byte: string }[] = [];
  let prefix = '';
  for (const byte of display.split(':')) {
    prefix = prefix ? `${prefix}:${byte}` : byte;
    bytes.push({ prefix, byte });
  }
  return (
    <code style={{ display: 'block', textWrap: 'balance' }}>
      {bytes.map(({ prefix: key, byte }) => (
        <Fragment key={key}>
          {key !== byte && <>:<wbr /></>}
          {byte}
        </Fragment>
      ))}
    </code>
  );
}

type CertificateAction = 'suffix' | 'reissue';

type Outcome = { ok: boolean; text: string };

/** Placeholder suffix for the name preview while the field is empty. */
const EXAMPLE_SUFFIX = 'lan';

/**
 * The board's own message for these statuses is an English diagnostic; each
 * one the board sends deliberately gets its own translated text.
 */
const ERROR_KEY_BY_STATUS: Record<number, string> = {
  400: 'settingsPage.certificate.errors.invalidSuffix',
  409: 'settingsPage.certificate.bridgeActive',
  504: 'settingsPage.certificate.errors.notApplied',
};

/**
 * HTTPS certificate card for the System tab: what the certificate covers, the
 * opt-in router DNS suffix, and reissue.
 *
 * The card is read over HTTPS, so this browser already has the certificate;
 * the install page's plain-HTTP address is named for other phones and
 * computers rather than linked as an install for this one.
 *
 * Both changes replace the certificate every phone and computer installed, so
 * each is confirmed and authenticated. The board answers only once the new
 * certificate is on disk; this browser is then sent to the plain-HTTP install
 * page, because its HTTPS page stops loading as soon as the board serves a
 * certificate it has not installed. A board reached over plain HTTP has no
 * install page to go to, so the card refreshes in place.
 *
 * The router's DHCP domain prefills the suffix field but is applied only when
 * the owner saves: every name in the certificate is one the board's key can
 * impersonate, so none is added on the network's say-so. During the bridge the
 * board refuses both changes, so both are disabled with the reason shown.
 */
export function CertificateCard() {
  const { t, i18n } = useTranslation();
  const [status, setStatus] = useState<CertificateStatus | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [suffix, setSuffix] = useState('');
  const [busy, setBusy] = useState<CertificateAction | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  // Bumped to re-read the board after a change that kept this page usable.
  const [revision, setRevision] = useState(0);
  const { requireLogin, loginDialog } = useLoginRetry();

  useEffect(() => {
    // Defined inside the effect (and guarded by ``active``) so a read already in
    // flight never writes state after this card unmounts or re-reads.
    let active = true;
    const read = async (): Promise<void> => {
      try {
        const response = await fetch(buildApiUrl('/api/tls/certificate'));
        if (!response.ok) throw new Error(`status ${response.status}`);
        const next = parseCertificateStatus(await response.json());
        if (!next) throw new Error('unexpected response');
        if (!active) return;
        setStatus(next);
        setSuffix(next.router_suffix || next.suggested_router_suffix);
        setUnavailable(false);
      } catch {
        if (active) setUnavailable(true);
      }
    };
    void read();
    return () => {
      active = false;
    };
  }, [revision]);

  const refresh = useCallback(() => setRevision((current) => current + 1), []);

  const submit = useCallback(
    async (action: CertificateAction, confirmText: string, path: string, body?: { router_suffix: string }) => {
      if (!confirm(confirmText)) return;
      setBusy(action);
      setOutcome(null);
      const send = async (): Promise<void> => {
        try {
          const response = await apiFetch(path, {
            method: 'POST',
            requiresAuth: true,
            ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
          });
          if (requireLogin(response, send)) return;
          const data = (await response.json().catch(() => ({}))) as { success?: boolean; replaced?: boolean };
          if (!response.ok || !data.success) {
            const key = ERROR_KEY_BY_STATUS[response.status] ?? 'settingsPage.certificate.errors.failed';
            setOutcome({ ok: false, text: t(key) });
            return;
          }
          if (!data.replaced) {
            setOutcome({ ok: true, text: t('settingsPage.certificate.unchanged') });
            refresh();
            return;
          }
          const setupUrl = certificateSetupUrl(getApiUrl());
          if (setupUrl) {
            window.location.assign(setupUrl);
            return;
          }
          setOutcome({ ok: true, text: t('settingsPage.certificate.updated') });
          refresh();
        } catch {
          setOutcome({ ok: false, text: t('settingsPage.certificate.errors.network') });
        } finally {
          setBusy(null);
        }
      };
      await send();
    },
    [requireLogin, refresh, t],
  );

  if (unavailable) {
    return (
      <Card className="mb-6">
        <CardHeader title={t('settingsPage.certificate.title')} />
        <p className="text-muted">{t('settingsPage.certificate.unavailable')}</p>
      </Card>
    );
  }
  if (!status) return null;

  const locked = status.bridge_active || busy !== null;
  const suggested =
    suffix !== '' && suffix === status.suggested_router_suffix && suffix !== status.router_suffix;
  const previewName = `${status.hostname}.${suffix.trim() || EXAMPLE_SUFFIX}`;
  const expires = status.not_after
    ? new Date(status.not_after).toLocaleDateString(i18n.language, { dateStyle: 'long' })
    : null;
  const installUrl = certificateSetupUrl(getApiUrl());

  return (
    <>
      {loginDialog}
      <Card className="mb-6">
        <CardHeader title={t('settingsPage.certificate.title')} />
        <p className="text-muted mb-4">
          {t('settingsPage.certificate.intro')}
          {installUrl && (
            <>
              {' '}
              <Trans
                i18nKey="settingsPage.certificate.installElsewhere"
                values={{ address: installUrl.replace(/\/$/, '') }}
                components={[<a key="install" href={installUrl} />]}
              />
            </>
          )}
        </p>

        <dl className="mb-4">
          <dt className="text-muted">{t('settingsPage.certificate.names')}</dt>
          <dd>{status.names.join(', ')}</dd>
          <dt className="text-muted">{t('settingsPage.certificate.fingerprint')}</dt>
          <dd>{status.sha256_display && <Fingerprint display={status.sha256_display} />}</dd>
          {expires && (
            <>
              <dt className="text-muted">{t('settingsPage.certificate.expires')}</dt>
              <dd>{expires}</dd>
            </>
          )}
        </dl>

        {status.bridge_active && (
          <Card variant="muted" className="mb-4">{t('settingsPage.certificate.bridgeActive')}</Card>
        )}

        <FormRow
          label={t('settingsPage.certificate.suffixLabel')}
          help={
            <>
              {t('settingsPage.certificate.suffixHelp', { name: previewName })}
              {suggested && <> {t('settingsPage.certificate.suffixSuggested')}</>}
            </>
          }
        >
          <div className="flex gap-4">
            <Input
              aria-label={t('settingsPage.certificate.suffixLabel')}
              value={suffix}
              placeholder={t('settingsPage.certificate.suffixPlaceholder')}
              disabled={locked}
              onChange={(e) => { setSuffix(e.target.value); setOutcome(null); }}
            />
            <Button
              disabled={locked || suffix === status.router_suffix}
              onClick={() =>
                submit('suffix', t('settingsPage.certificate.suffixConfirm'), '/api/tls/router-suffix', {
                  router_suffix: suffix,
                })
              }
            >
              {busy === 'suffix' ? t('settingsPage.certificate.saving') : t('settingsPage.certificate.save')}
            </Button>
          </div>
        </FormRow>

        <div className="mt-6">
          <strong>{t('settingsPage.certificate.reissueTitle')}</strong>
          <p className="text-muted mt-2 mb-4">{t('settingsPage.certificate.reissueIntro')}</p>
          <Button
            variant="danger"
            disabled={locked}
            onClick={() => submit('reissue', t('settingsPage.certificate.reissueConfirm'), '/api/tls/reissue')}
          >
            {busy === 'reissue' ? t('settingsPage.certificate.reissuing') : t('settingsPage.certificate.reissueButton')}
          </Button>
        </div>

        {outcome && (
          <Card variant={outcome.ok ? 'primary' : 'danger'} className="mt-4">{outcome.text}</Card>
        )}
      </Card>
    </>
  );
}
