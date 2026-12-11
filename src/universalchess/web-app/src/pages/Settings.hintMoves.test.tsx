// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import menuSchemaFixture from '../test/fixtures/menuSchema';

/**
 * Guards the Game tab's "Hint moves" select (the hint_multipv game setting).
 *
 * The board's ? hint offers this many moves on UP/DOWN. The board stores it as
 * an integer while the select edits strings, and a fresh install offers ten.
 *
 * How a regression manifests
 * --------------------------
 * - A missing FormSettings.game.hint_multipv field shows a blank select.
 * - A broken parse shows a stored count other than the stored one, or a
 *   hand-edited 50 outside the menu's 1-10.
 * - Dropping the integer coercion posts the string "4" where the form state
 *   holds a number, as it does for coach_multipv.
 */

const menuSchema: unknown = menuSchemaFixture;
const HINT_MOVES_LABEL = 'Hint moves';

const idleEngineStatus = {
  active: false, installing: false, engine: null, display_name: null,
  stage: null, message: '', percent: 0, interrupted: false, result: null,
};

interface JsonResponseLike {
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
  text: () => Promise<string>;
}

function jsonResponse(body: unknown, status = 200): JsonResponseLike {
  return { ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) };
}

class MockEventSource {
  url: string;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  constructor(url: string) { this.url = url; }
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

function settingsPayload(hintMultipv: string | undefined) {
  const game: Record<string, string> = {
    time_control: '0', analysis_mode: 'True', analysis_engine: 'stockfish',
    ponder: 'False', chess960: 'False', notation: 'figurine',
    coach_provider: 'none', coach_id: 'off',
  };
  if (hintMultipv !== undefined) game.hint_multipv = hintMultipv;
  return {
    PlayerOne: { type: 'human', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal', account: '' },
    PlayerTwo: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal', account: '' },
    game,
    lichess: { api_token: '', range: '', username: '' },
    sound: {},
    system: { inactivity_timeout: '900' },
    DATABASE: { database_uri: '' },
  };
}

let lastPostBody: Record<string, unknown> | null = null;

function mockFetch(hintMultipv: string | undefined) {
  lastPostBody = null;
  const fetchMock = vi.fn(async (url: string, init?: RequestInit): Promise<JsonResponseLike> => {
    const method = ((init?.method as string) ?? 'GET').toUpperCase();
    if (url === '/api/menu-schema') return jsonResponse(menuSchema);
    if (url === '/api/settings' && method === 'GET') return jsonResponse(settingsPayload(hintMultipv));
    if (url === '/api/settings' && method === 'POST') {
      lastPostBody = JSON.parse((init?.body as string) ?? '{}');
      return jsonResponse({ success: true });
    }
    if (url === '/api/accounts') return jsonResponse({ accounts: [] });
    if (url === '/api/engines/all') return jsonResponse([]);
    if (url === '/api/sprites') return jsonResponse(['default']);
    if (url === '/api/agents') return jsonResponse({ agents: [] });
    if (url === '/api/engines/status') return jsonResponse(idleEngineStatus);
    if (url.startsWith('/api/coaches')) return jsonResponse({ coaches: [], resolved: null });
    if (url.startsWith('/api/coach/models')) return jsonResponse({ models: [] });
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('EventSource', MockEventSource);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function renderSettings() {
  return render(
    <MemoryRouter initialEntries={['/settings/game']}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
    </MemoryRouter>
  );
}

describe('Settings hint moves select', () => {
  beforeEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it.each([
    // A fresh install offers ten moves, matching the board's default.
    { stored: undefined, shown: '10' },
    // A stored count reads back as itself.
    { stored: '3', shown: '3' },
    // A hand-edited count outside the menu is held to its 1-10.
    { stored: '50', shown: '10' },
    { stored: '0', shown: '1' },
  ])('shows $shown when $stored is stored', async ({ stored, shown }) => {
    mockFetch(stored);
    renderSettings();
    const select = await screen.findByRole('combobox', { name: HINT_MOVES_LABEL });
    expect(select).toHaveValue(shown);
  });

  it('saves the chosen count as an integer', async () => {
    // The board stores hint_multipv as an int; a string in the payload is the
    // coercion regression this guards.
    mockFetch(undefined);
    renderSettings();
    const select = await screen.findByRole('combobox', { name: HINT_MOVES_LABEL });
    fireEvent.change(select, { target: { value: '4' } });

    await waitFor(() => expect(lastPostBody).not.toBeNull());
    const game = (lastPostBody as Record<string, Record<string, unknown>>).game;
    expect(game.hint_multipv).toBe(4);
  });
});
