// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, cleanup } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';

/**
 * Guards the Live Board's perspective: the board must be drawn from the side the
 * e-paper diagram is drawn from, which the board reports as `board_from_black`.
 *
 * The reported regression: with White on the far side the web board still drew
 * White at the bottom, so it was upside down relative to the board and its
 * diagram. It manifests here as `boardOrientation` staying 'white' (or unset)
 * when the board reports Black at the bottom.
 */

interface CapturedBoard {
  boardOrientation?: 'white' | 'black';
}
let capturedBoard: CapturedBoard | null = null;

vi.mock('../components/ChessBoard', () => ({
  ChessBoard: (props: CapturedBoard) => {
    capturedBoard = props;
    return <div data-testid="board" />;
  },
}));
vi.mock('../utils/api', () => ({
  apiFetch: vi.fn().mockResolvedValue({ status: 200, ok: true, json: async () => ({}) }),
  buildApiUrl: (p: string) => p,
}));
vi.mock('../components/LoginDialog', () => ({ LoginDialog: () => null }));
vi.mock('../components/Analysis', () => ({ Analysis: () => null }));
vi.mock('../components/ClockDisplay', () => ({ ClockDisplay: () => <div /> }));
vi.mock('../components/CoachPanel', () => ({ CoachPanel: () => <div /> }));
vi.mock('../components/MoveTable', () => ({ MoveTable: () => <div /> }));
vi.mock('../hooks/useNotation', () => ({ useNotation: () => 'figurine' }));

let storeState: Record<string, unknown> = {};
vi.mock('../stores/gameStore', () => ({
  useGameStore: (selector: (s: Record<string, unknown>) => unknown) => selector(storeState),
}));

import { LiveBoard } from './LiveBoard';

const BASE_GAME = {
  fen: 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
  fen_full: '',
  pgn: '',
  move_number: 1,
  turn: 'w' as const,
  white: 'White',
  black: 'Black',
  result: null as string | null,
  termination: null as string | null,
  game_id: 1,
  game_over: false,
  last_move: null,
  pending_move: null,
  positions: null,
};

beforeEach(() => {
  capturedBoard = null;
});

afterEach(() => cleanup());

describe('LiveBoard orientation', () => {
  it.each([
    [true, 'black'],
    [false, 'white'],
  ] as const)('draws the board with board_from_black=%s from the %s side', (boardFromBlack, side) => {
    // The board reports which colour its diagram draws at the bottom; the web
    // board must use the same side. A regression leaves 'black' boards as 'white'.
    storeState = { gameState: { ...BASE_GAME, board_from_black: boardFromBlack }, clock: null };
    render(<LiveBoard />);
    expect(capturedBoard!.boardOrientation).toBe(side);
  });
});
