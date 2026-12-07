// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '@testing-library/jest-dom/vitest';
import i18n from '../i18n';
import { Games } from './Games';
import type { GameRecord } from '../types/game';

/**
 * Guards that a practice game is listed like any other game, marked as practice.
 *
 * Practice positions are now stored, so they appear in Games with the same
 * Resume, Analyze and Delete actions as a recorded game. Without a mark, a
 * practice game in progress is indistinguishable from the real game it paused.
 * How a regression manifests: the practice card has no Practice label or no
 * Resume button, or the recorded game's card is labelled Practice.
 */

const PRACTICE_PLAYER = 'Practice Player';
const RECORDED_PLAYER = 'Recorded Player';

function inProgressGame(id: number, white: string, practice: boolean): GameRecord {
  return {
    id,
    white,
    black: 'Engine',
    result: null,
    status: 'in_progress',
    practice,
    created_at: '2026-12-06T12:00:00Z',
    source: 'test',
  };
}

const games: GameRecord[] = [
  inProgressGame(2, PRACTICE_PLAYER, true),
  inProgressGame(1, RECORDED_PLAYER, false),
];

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ games }) })),
  );
});

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

async function cardFor(white: string): Promise<HTMLElement> {
  const name = await screen.findByText(white);
  const card = name.closest('.card');
  expect(card).not.toBeNull();
  return card as HTMLElement;
}

describe('Games practice mark', () => {
  it('labels only the practice game, and both can be resumed', async () => {
    render(
      <MemoryRouter>
        <Games />
      </MemoryRouter>,
    );
    const practiceCard = await cardFor(PRACTICE_PLAYER);
    const recordedCard = await cardFor(RECORDED_PLAYER);
    const practiceLabel = i18n.t('games.practice');

    expect(within(practiceCard).getByText(practiceLabel)).toBeInTheDocument();
    expect(within(recordedCard).queryByText(practiceLabel)).toBeNull();
    for (const card of [practiceCard, recordedCard]) {
      expect(within(card).getByRole('button', { name: i18n.t('games.resume') })).toBeInTheDocument();
    }
  });
});
