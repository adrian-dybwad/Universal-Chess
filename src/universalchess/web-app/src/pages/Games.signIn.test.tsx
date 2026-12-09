// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Games } from './Games';
import type { GameRecord } from '../types/game';

/**
 * The stored games are behind a login, so the Games page reads them with the
 * held credentials and, when the board refuses, asks for a login and reads
 * again once it succeeds.
 *
 * How a regression manifests
 * --------------------------
 * Reading without credentials makes every visit 401 even after logging in. A
 * 401 rendered as an empty list says "No games found" about a board full of
 * games; rendered as the unreachable card it blames the network. A login that
 * does not re-read leaves the prompt on screen after the user authenticated.
 */

// Stands in for the login form, exposing success so a test can authenticate.
vi.mock('../components/LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess }: { isOpen: boolean; onSuccess: () => void }) =>
    isOpen ? <button data-testid="login-submit" onClick={onSuccess}>login</button> : null,
}));

const CREDENTIALS = 'dGVzdGVyOnNlY3JldA=='; // base64 "tester:secret"
const AUTH_STORAGE_KEY = 'universal-chess-auth';
const GAMES_URL = '/api/games';
const GAME: GameRecord = {
  id: 7,
  white: 'Alice',
  black: 'Bob',
  result: '1-0',
  status: 'finished',
  practice: false,
  created_at: '2026-07-15T12:00:00Z',
  source: 'test',
};
const PGN_URL = `/getpgn/${GAME.id}`;
const PGN = '[White "Alice"]\n[Black "Bob"]\n\n1. e4 1-0';
const SIGN_IN_PROMPT = 'Sign in to see the games stored on this board.';

// Each URL's status; a URL absent here answers 200.
let statuses: Record<string, number>;
let fetchMock: ReturnType<typeof vi.fn>;

function respond(url: string) {
  const status = statuses[url] ?? 200;
  return {
    ok: status === 200,
    status,
    json: async () => ({ games: [GAME] }),
    text: async () => PGN,
  };
}

beforeEach(() => {
  statuses = {};
  fetchMock = vi.fn(async (input: RequestInfo | URL) => respond(String(input)));
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  localStorage.clear();
});

function renderGames() {
  return render(
    <MemoryRouter>
      <Games />
    </MemoryRouter>,
  );
}

/** The Authorization header each request to `url` carried, in order. */
function authorizationsSentTo(url: string): (string | undefined)[] {
  return fetchMock.mock.calls
    .filter(([requested]) => String(requested) === url)
    .map(([, init]) => ((init as RequestInit | undefined)?.headers as Record<string, string> | undefined)?.Authorization);
}

describe('Games behind a login', () => {
  it('sends the held credentials with the list and the PGN reads', async () => {
    localStorage.setItem(AUTH_STORAGE_KEY, CREDENTIALS);
    renderGames();
    await screen.findByText('Alice');
    fireEvent.click(screen.getByRole('button', { name: 'Show PGN' }));
    await screen.findByText(/1\. e4/);

    expect(authorizationsSentTo(GAMES_URL)).toEqual([`Basic ${CREDENTIALS}`]);
    expect(authorizationsSentTo(PGN_URL)).toEqual([`Basic ${CREDENTIALS}`]);
  });

  it('asks for a login when the board refuses the list, and lists the games after it', async () => {
    statuses[GAMES_URL] = 401;
    renderGames();

    expect(await screen.findByText(SIGN_IN_PROMPT)).toBeInTheDocument();
    expect(screen.queryByText('No games found')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    // The dialog waits for the user to ask for it rather than covering the page.
    expect(screen.queryByTestId('login-submit')).not.toBeInTheDocument();

    statuses[GAMES_URL] = 200;
    fireEvent.click(screen.getByRole('button', { name: 'Login' }));
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByText('Alice')).toBeInTheDocument();
    expect(screen.queryByText(SIGN_IN_PROMPT)).not.toBeInTheDocument();
    expect(authorizationsSentTo(GAMES_URL)).toHaveLength(2);
  });

  it('asks for a login when the board refuses a PGN, and shows it after the login', async () => {
    statuses[PGN_URL] = 401;
    renderGames();
    await screen.findByText('Alice');

    fireEvent.click(screen.getByRole('button', { name: 'Show PGN' }));
    statuses[PGN_URL] = 200;
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByText(/1\. e4/)).toBeInTheDocument();
    await waitFor(() => expect(authorizationsSentTo(PGN_URL)).toHaveLength(2));
  });
});
