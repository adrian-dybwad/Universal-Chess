// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import i18n from '../i18n';
import { useGameStore } from '../stores/gameStore';
import type { GameState } from '../types/game';
import { Positions } from './Positions';

/**
 * The confirmation shown before setting up a position pauses a game in progress.
 *
 * Its sentence names the position in bold. It was built from a fragment before
 * the name and one after it, which fixes the name's place in the sentence for
 * every language and needs an empty fragment where a language puts the name
 * first -- and i18next 27 renders an empty translation as the English one. It is
 * one `<Trans>` string now, which parses tags out of the translated text, so a
 * custom position's name -- typed by the user -- must stay text inside it.
 *
 * How a regression manifests: the description differs from the expected
 * sentence, with English words in a translation, the name missing or unbolded,
 * or markup from a name turned into elements.
 */

// Decorative preview board; not the subject, and react-chessboard is heavy.
vi.mock('../components/ChessBoard', () => ({ ChessBoard: () => <div data-testid="board" /> }));

// Custom names are shown prettified: `my_spot` reads as "My Spot".
const POSITION_NAME = 'my_spot';
const POSITION_LABEL = 'My Spot';
const POSITION_FEN = '8/8/8/8/8/8/8/K6k w - - 0 1';
const GAME_IN_PROGRESS = { game_over: false, pgn: '1. e4', move_number: 1 } as GameState;

function stubCustomPosition(name: string) {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      categories: [{ name: 'custom', positions: [{ name, fen: POSITION_FEN, hint: null }] }],
    }),
  })));
}

/** Render the custom category and click the tile labelled `label`; returns the dialog description. */
async function confirmSetUp(label: string): Promise<Element | null> {
  render(
    <MemoryRouter initialEntries={['/positions/custom']}>
      <Routes>
        <Route path="/positions/:category" element={<Positions />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('positions.setupAria', { name: label }) }));
  return document.querySelector('.dialog-description');
}

describe('Positions set-up confirmation', () => {
  beforeEach(() => {
    // jsdom has no IntersectionObserver; the preview tile stays a placeholder.
    vi.stubGlobal('IntersectionObserver', class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    });
    useGameStore.setState({ gameState: GAME_IN_PROGRESS });
  });

  afterEach(async () => {
    cleanup();
    vi.unstubAllGlobals();
    useGameStore.setState({ gameState: null });
    await i18n.changeLanguage('en');
  });

  it.each([
    ['en', `A game is in progress. Setting up ${POSITION_LABEL} will pause it. You can resume it again later.`],
    ['tr', `Bir oyun devam ediyor. ${POSITION_LABEL} kurmak onu duraklatır. Sonra yine sürdürebilirsin.`],
  ])('reads as one %s sentence naming the position in bold', async (language, sentence) => {
    await i18n.changeLanguage(language);
    stubCustomPosition(POSITION_NAME);

    const description = await confirmSetUp(POSITION_LABEL);

    expect(description?.textContent).toBe(sentence);
    expect(description?.querySelector('strong')?.textContent).toBe(POSITION_LABEL);
  });

  // No whitespace or underscores, so prettifying (which splits on them and
  // capitalizes a leading letter) leaves each name exactly as typed.
  it.each(['<0>first</0>', '<1>second</1>', '<strong>bold</strong>', '<img/src=x/onerror=alert(1)>'])(
    'shows a custom name containing markup as text: %s',
    async (name) => {
      stubCustomPosition(name);

      const description = await confirmSetUp(name);

      expect(description?.querySelectorAll('*')).toHaveLength(1);
      expect(description?.querySelector('strong')?.textContent).toBe(name);
    },
  );
});
