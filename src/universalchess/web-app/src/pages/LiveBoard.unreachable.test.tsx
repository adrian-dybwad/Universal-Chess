// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, cleanup, screen, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';

/**
 * Guards the live board's stand-in when the live connection to the board is lost.
 *
 * The live board read only the last game state, so with the board gone it kept
 * showing a stale position and a "Reconnecting" tag, and gave no hint that the
 * board's certificate may have changed. It now shows the "Can't reach the board"
 * card once the connection has been down for BOARD_UNREACHABLE_AFTER_MS, and
 * returns to the board as soon as the connection is back. How a regression
 * manifests: the card never appears, appears during a brief reconnect, or stays
 * up after the connection returns.
 */

vi.mock('../components/ChessBoard', () => ({ ChessBoard: () => <div data-testid="board" /> }));
vi.mock('../utils/api', () => ({
  apiFetch: vi.fn().mockResolvedValue({ status: 200, ok: true, json: async () => ({}) }),
  buildApiUrl: (p: string) => p,
  getApiUrl: () => 'https://dgt.local',
  getStoredCredentials: () => 'dGVzdDp0ZXN0',
}));
vi.mock('../components/LoginDialog', () => ({ LoginDialog: () => null }));
vi.mock('../components/Analysis', () => ({ Analysis: () => null }));
vi.mock('../components/CoachPanel', () => ({ CoachPanel: () => <div /> }));
vi.mock('../components/MoveTable', () => ({ MoveTable: () => <div /> }));
vi.mock('../components/ClockDisplay', () => ({ ClockDisplay: () => null }));
vi.mock('../hooks/useNotation', () => ({ useNotation: () => 'figurine' }));

let storeState: Record<string, unknown> = {};
vi.mock('../stores/gameStore', () => ({
  useGameStore: (selector: (s: Record<string, unknown>) => unknown) => selector(storeState),
}));

import { LiveBoard } from './LiveBoard';
import { BOARD_UNREACHABLE_AFTER_MS } from '../hooks/useBoardUnreachable';

const GAME = {
  fen: 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
  pgn: '',
  move_number: 1,
  turn: 'w' as const,
  white: 'White',
  black: 'Black',
  game_id: 1,
  game_over: false,
};

/** Just short of the threshold, so the card must not be up yet. */
const BEFORE_THRESHOLD_MS = BOARD_UNREACHABLE_AFTER_MS - 1;

function setConnection(connectionStatus: string): void {
  storeState = { ...storeState, connectionStatus };
}

function advance(ms: number): void {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  storeState = { gameState: { ...GAME }, stateVersion: 0, clock: null, connectionStatus: 'connected' };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const card = () => screen.queryByRole('alert', { name: /can't reach the board/i });

describe('LiveBoard when the board cannot be reached', () => {
  it.each(['reconnecting', 'disconnected'])(
    'shows the card once the connection has been %s for the threshold',
    (status) => {
      // Why: a lost connection must replace the stale position with guidance,
      // but not during an ordinary reconnect. How a regression manifests: the
      // card is up before the threshold, missing after it, or shown beside
      // the stale board instead of in its place.
      setConnection(status);
      render(<LiveBoard />);
      advance(BEFORE_THRESHOLD_MS);
      expect(card()).not.toBeInTheDocument();
      expect(screen.getByTestId('board')).toBeInTheDocument();

      advance(1);
      expect(card()).toBeInTheDocument();
      expect(screen.queryByTestId('board')).not.toBeInTheDocument();
      expect(screen.getByRole('link', { name: /set up the certificate/i })).toHaveAttribute(
        'href',
        'http://dgt.local/ca-install',
      );
    },
  );

  it('never shows the card while connected', () => {
    // Why: a timer that runs regardless of the status would hide a working
    // board. How a regression manifests: the card appears after the threshold
    // even though the status is connected.
    render(<LiveBoard />);
    advance(BOARD_UNREACHABLE_AFTER_MS * 3);
    expect(card()).not.toBeInTheDocument();
  });

  it('returns to the board when the connection comes back', () => {
    // Why: the live board has no Retry; the connection returning is the
    // recovery. How a regression manifests: the card stays up after the status
    // is connected again, and only a reload brings the board back.
    setConnection('reconnecting');
    const { rerender } = render(<LiveBoard />);
    advance(BOARD_UNREACHABLE_AFTER_MS);
    expect(card()).toBeInTheDocument();

    setConnection('connected');
    rerender(<LiveBoard />);
    expect(card()).not.toBeInTheDocument();
    expect(screen.getByTestId('board')).toBeInTheDocument();
  });

  it('starts the wait again after a reconnect, so a short second drop shows no card', () => {
    // Why: the threshold measures one continuous outage. How a regression
    // manifests: the time from the first outage carries over, and the card
    // appears immediately on the next brief reconnect.
    setConnection('reconnecting');
    const { rerender } = render(<LiveBoard />);
    advance(BEFORE_THRESHOLD_MS);
    setConnection('connected');
    rerender(<LiveBoard />);
    setConnection('reconnecting');
    rerender(<LiveBoard />);
    advance(BEFORE_THRESHOLD_MS);
    expect(card()).not.toBeInTheDocument();
  });
});
