// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Analyze } from './Analyze';

/**
 * A stored game is behind a login, so Analyze reads its PGN and positions with
 * the held credentials and, when the board refuses, asks for a login and loads
 * the game once it succeeds.
 *
 * How a regression manifests
 * --------------------------
 * A read without `requiresAuth` sends no credentials, so the page 401s even
 * after a login. A 401 shown as "Game not found" tells the user a game they
 * just opened from the list does not exist. A login that does not reload
 * leaves the prompt up after the user authenticated.
 */

const apiFetchMock = vi.fn();
vi.mock('../utils/api', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  buildApiUrl: (p: string) => p,
  getApiUrl: () => 'http://dgt.local',
  // Read by the login prompt to tell wrong credentials from absent ones.
  getStoredCredentials: () => null,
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
    </MemoryRouter>,
  );
}

/** The options each read of `url` was made with, in order. */
function optionsFor(url: string): unknown[] {
  return apiFetchMock.mock.calls.filter(([requested]) => requested === url).map(([, init]) => init);
}

describe('Analyze behind a login', () => {
  it('reads the PGN and the positions with credentials', async () => {
    renderAnalyze();
    await screen.findByTestId('gameview');

    expect(optionsFor(PGN_URL)).toEqual([{ requiresAuth: true }]);
    expect(optionsFor(POSITIONS_URL)).toEqual([{ requiresAuth: true }]);
  });

  it('asks for a login when the board refuses the game, and loads it after the login', async () => {
    refused = true;
    renderAnalyze();

    expect(await screen.findByText(SIGN_IN_PROMPT)).toBeInTheDocument();
    expect(screen.queryByText('Game not found')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('login-submit')).not.toBeInTheDocument();

    refused = false;
    fireEvent.click(screen.getByRole('button', { name: 'Login' }));
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByTestId('gameview')).toBeInTheDocument();
    expect(screen.queryByText(SIGN_IN_PROMPT)).not.toBeInTheDocument();
    expect(optionsFor(PGN_URL)).toHaveLength(2);
    expect(optionsFor(POSITIONS_URL)).toHaveLength(2);
  });
});
