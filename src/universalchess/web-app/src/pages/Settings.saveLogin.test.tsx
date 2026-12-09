// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import { LoginPrompt } from '../components/LoginPrompt';
import { useSettingsStore } from '../stores/settingsStore';
import menuSchemaFixture from '../test/fixtures/menuSchema';

/**
 * A setting changed in a browser the board has not signed in.
 *
 * Every value setting saves itself as it is changed, and the board refuses the
 * save without a login. The page asks for one; what it shows meanwhile and
 * afterwards must be what the board holds.
 *
 * How a regression manifests
 * --------------------------
 * - "Could not save. Check your connection" appears while the login dialog is
 *   still open, or after Cancel: the connection was never the problem.
 * - After Cancel the toggle stays where it was moved, showing a value the board
 *   never stored.
 * - After the login the change is not saved, or is saved without the page
 *   saying so.
 * - The save re-sent after the login carries an API key still being typed on
 *   the Agents tab, which only that agent's Save button may write.
 */

vi.mock('../components/LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess, onClose }: { isOpen: boolean; onSuccess: () => void; onClose: () => void }) =>
    isOpen ? (
      <div data-testid="login-dialog">
        <button data-testid="login-submit" onClick={onSuccess}>submit</button>
        <button data-testid="login-cancel" onClick={onClose}>cancel</button>
      </div>
    ) : null,
}));

const menuSchema: unknown = menuSchemaFixture;

const SAVE_ERROR = 'Could not save. Check your connection and try again.';
const SAVED = 'Saved';
const AGENT_ID = 'anthropic';
const TYPED_KEY = 'sk-half-typed';

const AGENT = {
  id: AGENT_ID, name: 'Anthropic', description: '', info_url: '',
  requires_base_url: false, default_model: '', supports_model_listing: false, fields: [],
  api_key_set: false, configured: false, model: '', base_url: '',
};

const idleEngineStatus = {
  active: false, installing: false, engine: null, display_name: null,
  stage: null, message: '', percent: 0, interrupted: false, result: null,
};

const settingsPayload = {
  PlayerOne: { type: 'human', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
  PlayerTwo: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
  game: { time_control: '0', analysis_mode: 'True', analysis_engine: 'stockfish', notation: 'figurine', coach_provider: 'none', coach_id: 'off' },
  lichess: { api_token: '', range: '', username: '' },
  sound: { sound: 'on', key_press: 'on', game_event: 'on', piece_event: 'on', error: 'on' },
  system: { inactivity_timeout: '900' },
  DATABASE: { database_uri: '' },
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
  constructor(url: string) { this.url = url; }
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

const CLEAR_KEY_URL = `/api/agents/${AGENT_ID}/clear-key`;
const CLEAR_KEY_FAILURE = 'Could not remove the key. Try again.';

// False models a browser the board has not signed in: every POST is 401.
let signedIn: boolean;
let saveBodies: Record<string, Record<string, unknown>>[];
// Whether the board holds a key for AGENT, which is what offers Clear saved key.
let agentKeySaved: boolean;
let clearKeyPosts: number;

beforeEach(() => {
  signedIn = false;
  saveBodies = [];
  agentKeySaved = false;
  clearKeyPosts = 0;
  useSettingsStore.setState({ raw: null, loaded: false, revision: 0, pendingKeys: new Set<string>() });
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit): Promise<JsonResponseLike> => {
    const method = ((init?.method as string) ?? 'GET').toUpperCase();
    const refused = jsonResponse({ error: 'Authentication required' }, 401);
    if (url === '/api/settings' && method === 'POST') {
      saveBodies.push(JSON.parse(String(init?.body)));
      return signedIn ? jsonResponse({ success: true }) : refused;
    }
    if (url === CLEAR_KEY_URL && method === 'POST') {
      clearKeyPosts += 1;
      if (!signedIn) return refused;
      agentKeySaved = false;
      return jsonResponse({ success: true });
    }
    if (url === '/api/settings') return jsonResponse(settingsPayload);
    if (url === '/api/menu-schema') return jsonResponse(menuSchema);
    if (url === '/api/agents') {
      return jsonResponse({ agents: [{ ...AGENT, api_key_set: agentKeySaved, configured: agentKeySaved }] });
    }
    if (url === '/api/engines/all') return jsonResponse([]);
    if (url === '/api/engines/status') return jsonResponse(idleEngineStatus);
    if (url.startsWith('/api/coaches')) return jsonResponse({ coaches: [], resolved: null });
    if (url.startsWith('/api/coach/models')) return jsonResponse({ models: [] });
    return jsonResponse({});
  }));
  vi.stubGlobal('EventSource', MockEventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function renderSettings(tab: string) {
  return render(
    <MemoryRouter initialEntries={[`/settings/${tab}`]}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
      <LoginPrompt />
    </MemoryRouter>,
  );
}

/** The Key Press switch, found through its row since the tab has five switches. */
async function findKeyPressSwitch(): Promise<HTMLElement> {
  const label = await screen.findByText('Key Press');
  const row = label.closest('.form-row');
  if (!row) throw new Error('Key Press row not found');
  return within(row as HTMLElement).getByRole('switch');
}

/** Turn Key Press off and wait for the board to refuse the save. */
async function turnKeyPressOffSignedOut(): Promise<HTMLElement> {
  const keyPress = await findKeyPressSwitch();
  expect(keyPress).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(keyPress);
  await screen.findByTestId('login-dialog');
  return keyPress;
}

describe('A setting saved without a login', () => {
  it('reports no save failure while the login dialog is open', async () => {
    // The save is waiting on the user, not failed. The regression: the
    // connection error is already on the page behind the dialog.
    renderSettings('sound');
    await turnKeyPressOffSignedOut();

    expect(screen.queryByText(SAVE_ERROR)).not.toBeInTheDocument();
  });

  it('puts the toggle back to the board value and reports no failure when the login is cancelled', async () => {
    // The board still has Key Press on. The regression: the switch stays off
    // after Cancel, and the connection error is shown.
    renderSettings('sound');
    const keyPress = await turnKeyPressOffSignedOut();

    fireEvent.click(screen.getByTestId('login-cancel'));

    await waitFor(() => expect(keyPress).toHaveAttribute('aria-checked', 'true'));
    expect(screen.queryByText(SAVE_ERROR)).not.toBeInTheDocument();
    expect(saveBodies).toHaveLength(1);
  });

  it('saves the change after the login and says it was saved', async () => {
    // The regression: no second save, a second save without the change, or the
    // status line left on the error from the refused save.
    renderSettings('sound');
    const keyPress = await turnKeyPressOffSignedOut();

    signedIn = true;
    fireEvent.click(screen.getByTestId('login-submit'));

    expect(await screen.findByText(SAVED)).toBeInTheDocument();
    expect(screen.queryByText(SAVE_ERROR)).not.toBeInTheDocument();
    expect(saveBodies).toHaveLength(2);
    expect(saveBodies[1].sound.key_press).toBe('off');
    expect(keyPress).toHaveAttribute('aria-checked', 'false');
  });

  it('leaves an API key being typed out of the save re-sent after the login', async () => {
    // The automatic save never writes agent keys; only the agent's Save button
    // does. The regression: the re-sent save writes the half-typed key, which
    // shows here as coach_api_key_anthropic in its game section.
    renderSettings('agents');
    fireEvent.change(await screen.findByPlaceholderText(/enter/i), { target: { value: TYPED_KEY } });
    fireEvent.click(screen.getByRole('button', { name: 'Sound' }));
    await turnKeyPressOffSignedOut();

    signedIn = true;
    fireEvent.click(screen.getByTestId('login-submit'));

    await waitFor(() => expect(saveBodies).toHaveLength(2));
    for (const body of saveBodies) {
      expect(body.game).not.toHaveProperty(`coach_api_key_${AGENT_ID}`);
    }
  });
});

describe('Clearing a saved agent key without a login', () => {
  /** Confirm Clear saved key and wait for the board to refuse it. */
  async function clearKeySignedOut(confirm: ReturnType<typeof vi.fn>): Promise<void> {
    agentKeySaved = true;
    vi.stubGlobal('confirm', confirm);
    renderSettings('agents');
    fireEvent.click(await screen.findByRole('button', { name: 'Clear saved key' }));
    await screen.findByTestId('login-dialog');
  }

  it('asks for a login, shows no failure, and clears the key after it without asking again', async () => {
    // The user already confirmed; the login is the only thing missing. The
    // regression: "Could not remove the key" with no dialog, no second
    // request after the login, or the confirmation asked a second time.
    const confirm = vi.fn(() => true);
    await clearKeySignedOut(confirm);
    expect(screen.queryByText(CLEAR_KEY_FAILURE)).not.toBeInTheDocument();

    signedIn = true;
    fireEvent.click(screen.getByTestId('login-submit'));

    await waitFor(() => expect(clearKeyPosts).toBe(2));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Clear saved key' })).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(CLEAR_KEY_FAILURE)).not.toBeInTheDocument();
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it('keeps the key, with no failure shown, when the login is cancelled', async () => {
    // Nothing failed; the user chose not to log in. The regression: the
    // failure line appears after Cancel, or the key is cleared anyway.
    await clearKeySignedOut(vi.fn(() => true));

    fireEvent.click(screen.getByTestId('login-cancel'));

    await waitFor(() => expect(screen.queryByTestId('login-dialog')).not.toBeInTheDocument());
    expect(screen.queryByText(CLEAR_KEY_FAILURE)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear saved key' })).toBeInTheDocument();
    expect(clearKeyPosts).toBe(1);
  });
});
