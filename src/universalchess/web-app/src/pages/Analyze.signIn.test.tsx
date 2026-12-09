// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Analyze } from './Analyze';
import { LoginPrompt } from '../components/LoginPrompt';

/**
 * A stored game is behind a login. The browser signs the reads in with the
 * board's session cookie; when the board refuses, Analyze opens the login
 * dialog itself and loads the game once it succeeds.
 *
 * How a regression manifests
 * --------------------------
 * A 401 shown as "Game not found" tells the user a game they just opened from
 * the list does not exist. A page that waits for its Login button to be found
 * leaves a sign-in line with no dialog. A login that does not reload leaves the
 * prompt up after the user authenticated.
 */

const apiFetchMock = vi.fn();
vi.mock('../utils/api', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  buildApiUrl: (p: string) => p,
  getApiUrl: () => 'http://dgt.local',
}));

vi.mock('../components/GameView', () => ({
  GameView: () => <div data-testid="gameview" />,
}));

// Stands in for the login form, exposing success so a test can authenticate.
vi.mock('../components/LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess }: { isOpen: boolean; onSuccess: () => void }) =>
    isOpen ? <button data-testid="login-submit" onClick={onSuccess}>login</button> : null,
}));

const GAME_ID = '5';
const PGN_URL = `/getpgn/${GAME_ID}`;
const POSITIONS_URL = `/api/games/${GAME_ID}/positions`;
const PGN = '[White "Alice"]\n[Black "Bob"]\n[Result "1-0"]\n\n1. Ke2 1-0';
const SIGN_IN_PROMPT = 'Sign in to review this game.';

let refused: boolean;

beforeEach(() => {
  refused = false;
  apiFetchMock.mockReset();
  apiFetchMock.mockImplementation((url: string) => {
    if (refused && (url === PGN_URL || url === POSITIONS_URL)) {
      return Promise.resolve({ ok: false, status: 401, text: async () => '', json: async () => ({}) });
    }
    if (url === PGN_URL) return Promise.resolve({ ok: true, status: 200, text: async () => PGN });
    if (url === POSITIONS_URL) {
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ positions: [] }) });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
  });
});

afterEach(() => cleanup());

function renderAnalyze() {
  return render(
    <MemoryRouter initialEntries={[`/analyze/${GAME_ID}`]}>
      <Routes>
        <Route path="/analyze/:gameId" element={<Analyze />} />
      </Routes>
      <LoginPrompt />
    </MemoryRouter>,
  );
}

/** The reads of `url` made so far. */
function readsOf(url: string): unknown[] {
  return apiFetchMock.mock.calls.filter(([requested]) => requested === url);
}

describe('Analyze behind a login', () => {
  it('opens the login dialog when the board refuses the game, and loads it after the login', async () => {
    // The game is what the page is for, so its refusal asks for the login
    // unprompted. Without that, login-submit never appears and the find fails.
    refused = true;
    renderAnalyze();

    expect(await screen.findByText(SIGN_IN_PROMPT)).toBeInTheDocument();
    expect(screen.queryByText('Game not found')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();

    refused = false;
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByTestId('gameview')).toBeInTheDocument();
    expect(screen.queryByText(SIGN_IN_PROMPT)).not.toBeInTheDocument();
    expect(readsOf(PGN_URL)).toHaveLength(2);
    expect(readsOf(POSITIONS_URL)).toHaveLength(2);
  });
});
