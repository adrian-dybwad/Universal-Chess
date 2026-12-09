// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import { useSettingsStore } from '../stores/settingsStore';
import menuSchemaFixture from '../test/fixtures/menuSchema';

/**
 * Guards which colour stands at the near end of the board, as the web Players
 * tab shows and sets it.
 *
 * Why this test exists: the colour was a board-only row inside Player 1's
 * detail, so the web had no way to set it, and the web cards were titled
 * "Player 1 (White by default)" / "Player 2 (Black by default)" whatever was
 * configured. The near end is the end with the display; Player 1 sits there
 * and plays the colour standing there. One Near side control between the two
 * cards sets it, and each card is titled with its colour and side.
 *
 * How a regression manifests: a card title stays static or names the wrong
 * colour, the Near side control is missing or sits inside a card, a colour
 * picker reappears inside a card, or choosing Black does not save
 * PlayerOne.color.
 */

const menuSchema: unknown = menuSchemaFixture;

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

interface CoachSettings {
  coach_id: string;
  coach_provider: string;
}

const COACH_OFF: CoachSettings = { coach_id: 'off', coach_provider: 'none' };
/** The Coach on with an agent that has its key, as on a board using the coach. */
const COACH_ON: CoachSettings = { coach_id: 'auto', coach_provider: 'anthropic' };

const CONFIGURED_AGENT = {
  id: COACH_ON.coach_provider, name: 'Anthropic', description: '', info_url: '',
  requires_base_url: false, default_model: '', supports_model_listing: false, fields: [],
  api_key_set: true, configured: true, model: '', base_url: '',
};

function settingsPayload(player1Color: string, coach: CoachSettings = COACH_OFF) {
  return {
    PlayerOne: { type: 'human', name: '', color: player1Color, engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
    PlayerTwo: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
    game: { time_control: '0', analysis_mode: 'True', analysis_engine: 'stockfish', notation: 'figurine', ...coach },
    lichess: { api_token: '', range: '', username: '' },
    sound: {},
    system: { inactivity_timeout: '900' },
    DATABASE: { database_uri: '' },
  };
}

let lastPostBody: { PlayerOne?: Record<string, unknown> } | null = null;

function mockFetch(player1Color: string, coach: CoachSettings = COACH_OFF) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit): Promise<JsonResponseLike> => {
    const method = ((init?.method as string) ?? 'GET').toUpperCase();
    if (url === '/api/menu-schema') return jsonResponse(menuSchema);
    if (url === '/api/settings' && method === 'GET') return jsonResponse(settingsPayload(player1Color, coach));
    if (url === '/api/settings' && method === 'POST') {
      lastPostBody = JSON.parse((init?.body as string) ?? '{}');
      return jsonResponse({ success: true });
    }
    if (url === '/api/accounts') return jsonResponse({ accounts: [] });
    if (url.startsWith('/api/engines/') && url.endsWith('/levels'))
      return jsonResponse([{ value: 'Default', label: 'Default' }]);
    if (url === '/api/engines/all') return jsonResponse([]);
    if (url === '/api/sprites') return jsonResponse(['default']);
    if (url === '/api/agents') return jsonResponse({ agents: [CONFIGURED_AGENT] });
    if (url === '/api/engines/status') return jsonResponse(idleEngineStatus);
    if (url.startsWith('/api/coaches')) return jsonResponse({ coaches: [], resolved: null });
    if (url.startsWith('/api/coach/models')) return jsonResponse({ models: [] });
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('EventSource', MockEventSource);
}

beforeEach(() => {
  lastPostBody = null;
  // The store is a singleton; reset so a prior test's settings do not leak.
  useSettingsStore.setState({ raw: null, loaded: false, revision: 0, pendingKeys: new Set<string>() });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function renderPlayers() {
  return render(
    <MemoryRouter initialEntries={['/settings/players']}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
    </MemoryRouter>
  );
}

function isBefore(first: Node, second: Node): boolean {
  return Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);
}

describe('Players tab: which colour stands at the near end', () => {
  it.each([
    ['white', 'White · near side', 'Black · far side'],
    ['black', 'Black · near side', 'White · far side'],
  ])('titles each card by its colour and side when Player 1 is %s', async (color, nearTitle, farTitle) => {
    // A static "Player 1 (White by default)" title fails both rows; a title that
    // ignores the colour fails the black row.
    mockFetch(color);
    renderPlayers();

    expect(await screen.findByRole('heading', { name: nearTitle })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: farTitle })).toBeInTheDocument();
  });

  it('puts one Near side control between the two cards and no colour picker inside them', async () => {
    // The control changes both seats, so it sits between them. A picker left in
    // Player 1's card shows as a second control naming White/Black, and a Near
    // side control inside a card shows as being after the far-side title.
    mockFetch('white');
    renderPlayers();

    const nearTitle = await screen.findByRole('heading', { name: 'White · near side' });
    const farTitle = screen.getByRole('heading', { name: 'Black · far side' });
    const nearSide = screen.getByRole('combobox', { name: 'Near side' });

    expect(isBefore(nearTitle, nearSide)).toBe(true);
    expect(isBefore(nearSide, farTitle)).toBe(true);
    expect(screen.queryByRole('combobox', { name: 'Color' })).not.toBeInTheDocument();
  });

  it.each([
    ['off', COACH_OFF],
    ['on', COACH_ON],
  ])('saves Black at the near end and retitles both cards with the Coach %s', async (_label, coach) => {
    // Choosing Black must reach the board as PlayerOne.color, the one setting
    // the sensors, the diagram, and the players all follow. With the Coach on,
    // the save was dropped before any request: the auto-save refused to store
    // "a coach with no ready agent", judged from an agent list this tab never
    // loads. A regression shows as no POST (so no login prompt either), a POST
    // without the colour, or titles that do not move.
    mockFetch('white', coach);
    renderPlayers();

    const nearSide = await screen.findByRole('combobox', { name: 'Near side' });
    fireEvent.change(nearSide, { target: { value: 'black' } });

    await waitFor(() => expect(lastPostBody?.PlayerOne?.color).toBe('black'));
    expect(screen.getByRole('heading', { name: 'Black · near side' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'White · far side' })).toBeInTheDocument();
  });
});
