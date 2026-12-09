import { useTranslation } from 'react-i18next';
import { Button, Card } from './ui';
import './SignInRequiredCard.css';

/**
 * Page-level stand-in for content the board serves only after a login.
 *
 * Says what the login is for and offers the one way in. The login dialog opens
 * when the user asks for it rather than over the page on every visit, and the
 * card is not an error: the board answered, it is waiting to be told who is
 * asking.
 */
export function SignInRequiredCard({ message, onSignIn }: { message: string; onSignIn: () => void }) {
  const { t } = useTranslation();
  return (
    <Card className="sign-in-required">
      <p className="sign-in-required-body">{message}</p>
      <Button variant="primary" onClick={onSignIn}>
        {t('login.login')}
      </Button>
    </Card>
  );
}
