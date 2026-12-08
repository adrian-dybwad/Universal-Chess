// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import type { EngineDefinition } from '../types/game';
import menuSchemaFixture from '../test/fixtures/menuSchema';
import { makeEngine, installedEngine } from '../test/fixtures/engine';

/**
 * Guards the license line and source link on an engine card.
 *
 * Why this test exists: an engine installed from a release archive is a copy
 * of someone's licensed work. The card names the license each engine is under,
 * and for a prebuilt links to the published source of that exact build, the
 * address the archive's notices carry (`source_url`).
 *
 * How a regression manifests: the license is missing from a card, the source
 * link is shown for an engine built on the board (no `source_url`), or a
 * `source_url` that is not an http(s) address becomes a clickable href.
 */

const menuSchema: unknown = menuSchemaFixture;

const SOURCE_URL = 'https://example.invalid/releases/download/engines-1/claudia-arm64-source.tar.gz';
const SOURCE_LINK_TEXT = 'Source of this build';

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
  constructor(url: string) {
    this.url = url;
  }
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

function mockFetch(engines: EngineDefinition[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string): Promise<JsonResponseLike> => {
      if (url === '/api/menu-schema') return jsonResponse(menuSchema);
      if (url === '/api/settings') {
        return jsonResponse({
          PlayerOne: { type: 'human', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
          PlayerTwo: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
          game: { time_control: '0', analysis_mode: 'True', analysis_engine: 'stockfish', notation: 'figurine', coach_provider: 'none', coach_id: 'off' },
          lichess: { api_token: '', range: '' },
          sound: {}, system: { inactivity_timeout: '900' }, DATABASE: { database_uri: '' },
        });
      }
      if (url === '/api/engines/all') return jsonResponse(engines);
      if (url === '/api/sprites') return jsonResponse(['default']);
      if (url === '/api/agents') return jsonResponse({ agents: [] });
      if (url === '/api/engines/status') return jsonResponse(idleEngineStatus);
      if (url.startsWith('/api/coaches')) return jsonResponse({ coaches: [], resolved: null });
      if (url.startsWith('/api/coach/models')) return jsonResponse({ models: [] });
      return jsonResponse({});
    })
  );
  vi.stubGlobal('EventSource', MockEventSource);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

function renderEnginesTab() {
  return render(
    <MemoryRouter initialEntries={['/settings/engines']}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
    </MemoryRouter>
  );
}

async function findEngineCard(displayName: string): Promise<HTMLElement> {
  const title = await screen.findByText(displayName);
  const card = title.closest('.engine-card');
  if (!card) throw new Error(`Engine card for ${displayName} not found`);
  return card as HTMLElement;
}

describe('Engine card license and source', () => {
  it('names the license of an engine that is not installed', async () => {
    // The license comes from the catalog, so it shows before any install.
    // Failure: the line is missing, or another engine's license is shown.
    mockFetch([
      makeEngine({ name: 'reckless', display_name: 'Reckless', license_id: 'AGPL-3.0' }),
      makeEngine({ name: 'claudia', display_name: 'Claudia', license_id: 'BSD-3-Clause' }),
    ]);
    renderEnginesTab();

    expect(within(await findEngineCard('Reckless')).getByText('License: AGPL-3.0')).toBeInTheDocument();
    expect(within(await findEngineCard('Claudia')).getByText('License: BSD-3-Clause')).toBeInTheDocument();
  });

  it('links to the source of an installed prebuilt', async () => {
    // Failure: the link is missing, so the board offers no way to the source
    // of the binary it was given, or it points somewhere else.
    mockFetch([
      installedEngine({ name: 'claudia', display_name: 'Claudia', license_id: 'BSD-3-Clause', source_url: SOURCE_URL }),
    ]);
    renderEnginesTab();
    const card = await findEngineCard('Claudia');

    const link = within(card).getByRole('link', { name: SOURCE_LINK_TEXT });
    expect(link).toHaveAttribute('href', SOURCE_URL);
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('offers no source link for an engine built on the board', async () => {
    // A source build conveys nothing, so there is no published source for it.
    // Failure: a link with an empty or stale href appears.
    mockFetch([installedEngine({ name: 'claudia', display_name: 'Claudia', license_id: 'BSD-3-Clause' })]);
    renderEnginesTab();
    const card = await findEngineCard('Claudia');

    expect(within(card).getByText('License: BSD-3-Clause')).toBeInTheDocument();
    expect(within(card).queryByRole('link', { name: SOURCE_LINK_TEXT })).not.toBeInTheDocument();
  });

  it('does not turn a non-http source address into a link', async () => {
    // The address is payload data read from a file on the board. Failure: a
    // javascript: URL becomes a clickable href.
    mockFetch([
      installedEngine({ name: 'claudia', display_name: 'Claudia', license_id: 'BSD-3-Clause', source_url: 'javascript:alert(1)' }),
    ]);
    renderEnginesTab();
    const card = await findEngineCard('Claudia');

    expect(within(card).queryByRole('link', { name: SOURCE_LINK_TEXT })).not.toBeInTheDocument();
  });

  it('shows no license line for an engine with no known license', async () => {
    // An operator-added custom engine carries an empty license_id. Failure:
    // the card reads "License: " with nothing after it.
    mockFetch([makeEngine({ name: 'mycustom', display_name: 'My Custom', license_id: '' })]);
    renderEnginesTab();
    const card = await findEngineCard('My Custom');

    expect(within(card).queryByText(/^License:/)).not.toBeInTheDocument();
  });
});
