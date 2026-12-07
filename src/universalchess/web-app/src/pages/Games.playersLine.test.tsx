// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '@testing-library/jest-dom/vitest';
import i18n from '../i18n';
import { Games } from './Games';
import type { GameRecord } from '../types/game';

/**
 * Guards that a game card names each player's side in the app's language.
 *
 * The side markers were written into the page as "(W)" and "(B)", so a German
 * app labelled the black player "(B)" (Black) where German says "(S)"
 * (Schwarz). How a regression manifests: the card reads "(B)" in German, or the
 * name, marker and "vs" run together without spaces.
 */

const WHITE_NAME = 'Anna';
const BLACK_NAME = 'Boris';

const game: GameRecord = {
  id: 1,
  white: WHITE_NAME,
  black: BLACK_NAME,
  result: '1-0',
  status: 'finished',
  practice: false,
  created_at: '2026-07-15T12:00:00Z',
  source: 'test',
};

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ games: [game] }) })),
  );
});

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

async function playersLineText(): Promise<string> {
  render(
    <MemoryRouter>
      <Games />
    </MemoryRouter>,
  );
  const white = await screen.findByText(WHITE_NAME);
  const line = white.parentElement;
  expect(line).not.toBeNull();
  return (line!.textContent ?? '').replace(/\s+/g, ' ').trim();
}

describe('Games players line', () => {
  it.each([
    ['en', `${WHITE_NAME} (W) vs ${BLACK_NAME} (B)`],
    ['de', `${WHITE_NAME} (W) vs ${BLACK_NAME} (S)`],
    ['fr', `${WHITE_NAME} (B) vs ${BLACK_NAME} (N)`],
    ['ru', `${WHITE_NAME} (Б) vs ${BLACK_NAME} (Ч)`],
  ])('names the sides in %s', async (language, expected) => {
    await i18n.changeLanguage(language);
    expect(await playersLineText()).toBe(expected);
  });
});
