import { useState, useEffect, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { buildApiUrl, fetchLoginSession, logIn, logOut, type LoginOutcome } from '../utils/api';
import './ApiSettingsDialog.css'; // Reuse the same dialog styles

interface LoginDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: () => void;
}

// The message for each way a login can fail to sign in.
const LOGIN_FAILURE_MESSAGE_KEYS = {
  refused: 'common.invalidCredentials',
  failed: 'login.failed',
} satisfies Record<Exclude<LoginOutcome, 'signed-in'>, string>;

/**
 * Dialog for logging in to the board with a local account (the WebDAV/SSH one).
 *
 * The board checks the password and answers with a session cookie the page
 * cannot read, so the dialog keeps nothing, and `onSuccess` runs only once the
 * board has accepted.
 *
 * A gate around the form, which holds all the state and therefore exists only
 * while the dialog is open. Every opening then starts from an empty password
 * and no message, without an effect to clear the last attempt out of a form
 * that never went away.
 */
export function LoginDialog({ isOpen, onClose, onSuccess }: LoginDialogProps) {
  if (!isOpen) return null;
  return <LoginForm onClose={onClose} onSuccess={onSuccess} />;
}

function LoginForm({ onClose, onSuccess }: Omit<LoginDialogProps, 'isOpen'>) {
  const { t } = useTranslation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [rememberMe, setRememberMe] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [systemUsername, setSystemUsername] = useState('');
  const [signedInAs, setSignedInAs] = useState<string | null>(null);

  // The board's own account name, offered as the placeholder. Read when the
  // dialog opens rather than on every page load.
  useEffect(() => {
    fetch(buildApiUrl('/api/system/info'))
      .then(r => r.json())
      .then(data => { if (data.username) setSystemUsername(data.username); })
      .catch(() => {});
  }, []);

  // The account this browser is signed in as, if any, to offer Log out and fill
  // in its name. Only the board knows: the session cookie is HttpOnly.
  useEffect(() => {
    let cancelled = false;
    void fetchLoginSession().then(session => {
      if (cancelled || !session?.authenticated || !session.username) return;
      const name = session.username;
      setSignedInAs(name);
      setUsername(typed => typed || name);
    });
    return () => { cancelled = true; };
  }, []);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();

    if (!username.trim()) {
      setError(t('login.enterUsername'));
      return;
    }

    if (!password) {
      setError(t('login.enterPassword'));
      return;
    }

    setBusy(true);
    const outcome = await logIn(username.trim(), password, rememberMe);
    setBusy(false);
    if (outcome === 'signed-in') {
      onSuccess();
      return;
    }
    setError(t(LOGIN_FAILURE_MESSAGE_KEYS[outcome]));
  };

  const handleLogout = async () => {
    setBusy(true);
    const ended = await logOut();
    setBusy(false);
    if (!ended) {
      setError(t('login.logOutFailed'));
      return;
    }
    setSignedInAs(null);
    setPassword('');
    setError('');
  };

  return (
    <div className="dialog-overlay" onClick={onClose}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-header">
          <h3>{t('login.title')}</h3>
          <button className="dialog-close" onClick={onClose}>×</button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)}>
          <div className="dialog-body">
            <p className="dialog-description">
              {t('login.description')}
            </p>

            <div className="form-group">
              <label htmlFor="auth-username">{t('login.username')}</label>
              <input
                id="auth-username"
                type="text"
                value={username}
                onChange={(e) => {
                  setUsername(e.target.value);
                  setError('');
                }}
                placeholder={systemUsername || t('login.usernamePlaceholder')}
                autoComplete="username"
              />
            </div>

            <div className="form-group">
              <label htmlFor="auth-password">{t('login.password')}</label>
              <input
                id="auth-password"
                type="password"
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  setError('');
                }}
                placeholder={t('login.passwordPlaceholder')}
                autoComplete="current-password"
                autoFocus
              />
            </div>

            <div className="form-group">
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={rememberMe}
                  onChange={(e) => setRememberMe(e.target.checked)}
                />
                {t('login.rememberMe')}
              </label>
            </div>

            {error && <div className="form-error">{error}</div>}
          </div>

          <div className="dialog-footer">
            {signedInAs && (
              <button type="button" className="btn btn-ghost" onClick={() => void handleLogout()} disabled={busy}>
                {t('login.logOut')}
              </button>
            )}
            <div className="dialog-footer-right">
              <button type="button" className="btn btn-secondary" onClick={onClose}>
                {t('common.cancel')}
              </button>
              <button type="submit" className="btn btn-primary" disabled={busy}>
                {t('login.login')}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
