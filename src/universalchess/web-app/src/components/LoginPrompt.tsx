import { useEffect, useSyncExternalStore } from 'react';
import { useLocation } from 'react-router';
import { LoginDialog } from './LoginDialog';
import {
  cancelLogin,
  completeLogin,
  enterPage,
  isLoginPromptOpen,
  resetLoginPrompt,
  subscribeLoginPrompt,
} from '../stores/loginPromptStore';

/**
 * The app's one login dialog, opened for the requests `useLoginRetry` holds.
 *
 * Mounted once in the app shell, inside the router: a change of path is a new
 * page, whose refused reads may ask again after a Cancel on the last one.
 */
export function LoginPrompt() {
  const isOpen = useSyncExternalStore(subscribeLoginPrompt, isLoginPromptOpen);
  const { pathname } = useLocation();

  useEffect(() => {
    resetLoginPrompt();
    return resetLoginPrompt;
  }, []);

  useEffect(() => {
    enterPage();
  }, [pathname]);

  return <LoginDialog isOpen={isOpen} onClose={cancelLogin} onSuccess={() => void completeLogin()} />;
}
