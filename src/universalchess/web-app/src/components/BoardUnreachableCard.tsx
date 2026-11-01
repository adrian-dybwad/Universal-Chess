import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import { useRetryOnReconnect } from '../hooks/useRetryOnReconnect';
import { getApiUrl } from '../utils/api';
import { certificateSetupUrl } from '../utils/certificateSetup';
import { Button, Card } from './ui';
import './BoardUnreachableCard.css';

/** No-op retry for callers whose data returns with the live connection. */
const NO_RETRY = () => {};

/**
 * Page-level stand-in when the board cannot be reached.
 *
 * Replaces exception text ("Failed to fetch") and developer setup notes
 * (vite.config.ts, run-react) with a short explanation and two ways back:
 * Retry re-runs the caller's load, Reload refreshes the whole page. Retry
 * also runs when the navbar connection status transitions to connected, so a
 * reboot does not leave this card up until the user clicks. A caller with no
 * load to re-run (the live board) omits `onRetry`, and Reload is the primary
 * action.
 *
 * For an HTTPS board the card also says the certificate may have changed and
 * links to the board's plain-HTTP setup page. A browser that no longer trusts
 * the certificate gets no other clue: every request fails the same way as when
 * the board is off, and no HTTPS page from the board loads for it.
 */
export function BoardUnreachableCard({
  onRetry,
  onReload = () => {
    window.location.reload();
  },
}: {
  onRetry?: () => void;
  onReload?: () => void;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  useRetryOnReconnect(onRetry ?? NO_RETRY);
  const setupUrl = certificateSetupUrl(getApiUrl());
  return (
    <Card variant="danger" className="board-unreachable" role="alert" aria-labelledby={titleId}>
      <h2 id={titleId} className="board-unreachable-title">{t('connection.unavailableTitle')}</h2>
      <p className="board-unreachable-body">{t('connection.unavailableBody')}</p>
      {setupUrl && (
        <p className="board-unreachable-body">
          {t('connection.certificateHint')} <a href={setupUrl}>{t('connection.certificateSetupLink')}</a>
        </p>
      )}
      <div className="board-unreachable-actions">
        {onRetry && (
          <Button variant="primary" onClick={onRetry}>
            {t('common.retry')}
          </Button>
        )}
        <Button variant={onRetry ? 'secondary' : 'primary'} onClick={onReload}>
          {t('common.reload')}
        </Button>
      </div>
    </Card>
  );
}
