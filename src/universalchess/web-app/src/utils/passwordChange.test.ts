import { describe, it, expect } from 'vitest';
import { MIN_PASSWORD_LENGTH, passwordChangeProblem } from './passwordChange';

/**
 * Pins the Settings password form's checks to what the board enforces.
 *
 * How a regression manifests
 * --------------------------
 * The board refuses a new password shorter than 6 characters
 * (``_MIN_PASSWORD_LENGTH`` in web/app.py). A form that allowed 4 or 5 sent
 * them anyway, and the user saw the board's English-only error after the
 * localized form had said 4 was enough. Here the short cases return null
 * instead of ``tooShort``.
 */

const CURRENT = 'old-password';
const LONG_ENOUGH = 'x'.repeat(MIN_PASSWORD_LENGTH);
const ONE_SHORT = 'x'.repeat(MIN_PASSWORD_LENGTH - 1);

describe('passwordChangeProblem', () => {
  it('matches the minimum the board enforces', () => {
    expect(MIN_PASSWORD_LENGTH).toBe(6);
  });

  it.each([
    ['', LONG_ENOUGH, LONG_ENOUGH, 'currentRequired'],
    [CURRENT, '', '', 'newRequired'],
    [CURRENT, ONE_SHORT, ONE_SHORT, 'tooShort'],
    [CURRENT, 'abcd', 'abcd', 'tooShort'],
    [CURRENT, LONG_ENOUGH, `${LONG_ENOUGH}y`, 'mismatch'],
  ] as const)('current %j, new %j, confirm %j is %s', (current, next, confirm, problem) => {
    expect(passwordChangeProblem(current, next, confirm)).toBe(problem);
  });

  it('accepts a new password of exactly the minimum length that is confirmed', () => {
    expect(passwordChangeProblem(CURRENT, LONG_ENOUGH, LONG_ENOUGH)).toBeNull();
  });
});
