/**
 * Checks the Settings password form runs before posting a change.
 *
 * The board is the authority -- it re-checks everything -- so these only save a
 * round trip and show the reason in the user's language.
 */

/** The board's minimum, ``_MIN_PASSWORD_LENGTH`` in web/app.py. */
export const MIN_PASSWORD_LENGTH = 6;

/** A key under ``settingsPage.password`` naming what is wrong with the form. */
export type PasswordChangeProblem = 'currentRequired' | 'newRequired' | 'tooShort' | 'mismatch';

/** The first problem with the form's three fields, or null when it may be posted. */
export function passwordChangeProblem(
  currentPassword: string,
  newPassword: string,
  confirmPassword: string,
): PasswordChangeProblem | null {
  if (!currentPassword) return 'currentRequired';
  if (!newPassword) return 'newRequired';
  if (newPassword.length < MIN_PASSWORD_LENGTH) return 'tooShort';
  if (newPassword !== confirmPassword) return 'mismatch';
  return null;
}
