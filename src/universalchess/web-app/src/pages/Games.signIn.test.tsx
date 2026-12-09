// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Games } from './Games';
import { LoginPrompt } from '../components/LoginPrompt';
import type { GameRecord } from '../types/game';

/**
 * The stored games are behind a login. The browser signs the reads in with the
 * board's session cookie; when the board refuses, the Games page opens the
 * login dialog itself and reads again once it succeeds.
 *
 * How a regression manifests
 * --------------------------
 * A 401 rendered as an empty list says "No games found" about a board full of
 * games; rendered as the unreachable card it blames the network. A page that
 * waits for its Login button to be found leaves the user looking at a sign-in
 * line with no dialog. A login that does not re-read leaves the prompt on
 * screen after the user authenticated.
 */

// Stands in for the login form, exposing success and cancel.
vi.mock('../components/LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess, onClose }: { isOpen: boolean; onSuccess: () => void; onClose: () => void }) =>
    isOpen ? (
      <>
        <button data-testid="login-submit" onClick={onSuccess}>login</button>
        <button data-testid="login-cancel" onClick={onClose}>cancel</button>
      </>
    ) : null,
}));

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
});

function renderGames() {
  return render(
    <MemoryRouter>
      <Games />
      <LoginPrompt />
    </MemoryRouter>,
  );
}

/** The requests made to `url` so far. */
function requestsTo(url: string): unknown[] {
  return fetchMock.mock.calls.filter(([requested]) => String(requested) === url);
}

describe('Games behind a login', () => {
  it('opens the login dialog when the board refuses the list, and lists the games after it', async () => {
    // The list is what the page is for, so its refusal asks for the login
    // unprompted. Without that, login-submit never appears and the find fails.
    statuses[GAMES_URL] = 401;
    renderGames();

    expect(await screen.findByText(SIGN_IN_PROMPT)).toBeInTheDocument();
    expect(screen.queryByText('No games found')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    statuses[GAMES_URL] = 200;
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByText('Alice')).toBeInTheDocument();
    expect(screen.queryByText(SIGN_IN_PROMPT)).not.toBeInTheDocument();
    expect(requestsTo(GAMES_URL)).toHaveLength(2);
  });

  it('keeps a Login button after the dialog is cancelled, and lists the games after it', async () => {
    // Cancel is the user choosing to look signed out, not giving up on the
    // games: the page must still offer the way back in.
    statuses[GAMES_URL] = 401;
    renderGames();
    fireEvent.click(await screen.findByTestId('login-cancel'));

    expect(screen.getByText(SIGN_IN_PROMPT)).toBeInTheDocument();
    statuses[GAMES_URL] = 200;
    fireEvent.click(screen.getByRole('button', { name: 'Login' }));
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByText('Alice')).toBeInTheDocument();
    expect(requestsTo(GAMES_URL)).toHaveLength(2);
  });

  it('asks for a login when the board refuses a PGN, and shows it after the login', async () => {
    statuses[PGN_URL] = 401;
    renderGames();
    await screen.findByText('Alice');

    fireEvent.click(screen.getByRole('button', { name: 'Show PGN' }));
    statuses[PGN_URL] = 200;
    fireEvent.click(await screen.findByTestId('login-submit'));

    expect(await screen.findByText(/1\. e4/)).toBeInTheDocument();
    await waitFor(() => expect(requestsTo(PGN_URL)).toHaveLength(2));
  });
});
