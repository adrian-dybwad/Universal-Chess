// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import { LoginPrompt } from '../components/LoginPrompt';
import { setLiveStatus } from '../stores/liveStatusStore';
import menuSchemaFixture from '../test/fixtures/menuSchema';
import { makeEngine } from '../test/fixtures/engine';

/**
 * A Chess Engines control changed in a browser the board has not signed in.
 *
 * The shared engine defaults and the tablebase card save each change as it is
 * made, and the board refuses those saves without a login. The page must ask
 * for one, and every control must show what the board holds unless the board
 * stored the change.
 *
 * How a regression manifests
 * --------------------------
 * - No login dialog, and "Could not save shared engine defaults." (or "Could
 *   not update tablebases.") appears instead: the refusal is reported as a
 *   failure the user cannot act on.
 * - After Cancel, or after a save the board failed, the control stays where
 *   it was moved, showing a value the board never stored.
 * - After the login the change is not sent again, or sent changed.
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

const DEFAULTS_FAILURE = 'Could not save shared engine defaults.';
const TABLEBASE_FAILURE = 'Could not update tablebases.';
const FAILURES = [DEFAULTS_FAILURE, TABLEBASE_FAILURE];
const ENGINE_DEFAULTS_URL = '/api/engine-defaults';
const SYZYGY_URL = '/api/syzygy';

// Each slider maximum is distinct, which is how a test finds its slider.
const BOARD_DEFAULTS = {
  hash: 16,
  threads: 1,
  move_overhead: 100,
  syzygy_probe_limit: 5,
  syzygy_probe_depth: 1,
  syzygy_50_move_rule: true,
  hash_max_mb: 16,
  threads_max: 8,
  move_overhead_max: 1000,
  ram_mb: 8192,
  constrained: false,
};

const BOARD_SYZYGY = {
  enabled: false, ready: false, present: 0, expected: 145, bytes: 0,
  path: '/opt/universalchess/syzygy', download_mib: 939,
  free_bytes: 8 * 1024 * 1024 * 1024, ram_mb: 8192, constrained: false,
  downloading: false, percent: 0, message: '', error: null,
};

interface Control {
  name: string;
  url: string;
  /** Changes the control the way a user does, sending one save. */
  change: () => Promise<void>;
  /** The value the control shows. */
  shown: () => string;
  boardValue: string;
  changedValue: string;
  changedBody: Record<string, unknown>;
}

function sliderWithMax(max: number): HTMLInputElement {
  const slider = screen
    .getAllByRole('slider')
    .find((el) => (el as HTMLInputElement).max === String(max));
  if (!slider) throw new Error(`no slider with max ${max}`);
  return slider as HTMLInputElement;
}

function sliderControl(name: string, max: number, field: keyof typeof BOARD_DEFAULTS, to: number): Control {
  return {
    name,
    url: ENGINE_DEFAULTS_URL,
    change: async () => {
      const slider = sliderWithMax(max);
      fireEvent.change(slider, { target: { value: String(to) } });
      fireEvent.pointerUp(slider);
    },
    shown: () => sliderWithMax(max).value,
    boardValue: String(BOARD_DEFAULTS[field]),
    changedValue: String(to),
    changedBody: { [field]: to },
  };
}

function switchControl(name: string, url: string, boardOn: boolean, changedBody: Record<string, unknown>): Control {
  const find = () => screen.getByRole('switch', { name });
  return {
    name,
    url,
    change: async () => {
      fireEvent.click(find());
    },
    shown: () => find().getAttribute('aria-checked') ?? '',
    boardValue: String(boardOn),
    changedValue: String(!boardOn),
    changedBody,
  };
}

const CONTROLS: Control[] = [
  sliderControl('Hash', BOARD_DEFAULTS.hash_max_mb, 'hash', 8),
  sliderControl('Threads', BOARD_DEFAULTS.threads_max, 'threads', 4),
  sliderControl('Move overhead', BOARD_DEFAULTS.move_overhead_max, 'move_overhead', 200),
  sliderControl('Probe limit', 7, 'syzygy_probe_limit', 4),
  sliderControl('Probe depth', 20, 'syzygy_probe_depth', 6),
  switchControl('Honour 50-move rule', ENGINE_DEFAULTS_URL, true, { syzygy_50_move_rule: false }),
  switchControl('Use tablebases', SYZYGY_URL, false, { action: 'enable' }),
];

/** How the board answers a save: refused for want of a login, stored, or failed. */
let board: 'signedOut' | 'signedIn' | 'failing';
let posts: { url: string; body: Record<string, unknown> }[];

beforeEach(() => {
  board = 'signedOut';
  posts = [];
  setLiveStatus({
    activity: { active: false, activities: [] },
    engine: null,
    syzygy: BOARD_SYZYGY as unknown as Record<string, unknown>,
    engineDefaults: BOARD_DEFAULTS as unknown as Record<string, unknown>,
    wifi: null,
    bluetooth: null,
    updates: null,
    webBuild: null,
  });
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = ((init?.method as string) ?? 'GET').toUpperCase();
    const json = (body: unknown, status = 200) => ({
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
      text: async () => JSON.stringify(body),
    });
    if (method === 'POST' && (url === ENGINE_DEFAULTS_URL || url === SYZYGY_URL)) {
      const body: Record<string, unknown> = JSON.parse(String(init?.body));
      posts.push({ url, body });
      if (board === 'signedOut') return json({ error: 'Authentication required' }, 401);
      // No error text, so each card shows its own failure message.
      if (board === 'failing') return json({ success: false }, 500);
      if (url === SYZYGY_URL) return json({ success: true, ...BOARD_SYZYGY, enabled: body.action === 'enable' });
      return json({ success: true, ...BOARD_DEFAULTS, ...body });
    }
    if (url === '/api/menu-schema') return json(menuSchema);
    if (url === '/api/settings') {
      return json({
        PlayerOne: { type: 'human', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
        PlayerTwo: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal' },
        game: { time_control: '0', analysis_mode: 'True', analysis_engine: 'stockfish', notation: 'figurine', coach_provider: 'none', coach_id: 'off' },
        lichess: { api_token: '', range: '' },
        sound: {}, system: { inactivity_timeout: '900' }, DATABASE: { database_uri: '' },
      });
    }
    if (url === '/api/engines/all') return json([makeEngine({ name: 'stockfish', display_name: 'Stockfish' })]);
    if (url === '/api/engines/status') {
      return json({
        active: false, installing: false, engine: null, display_name: null,
        stage: null, message: '', percent: 0, interrupted: false, result: null,
      });
    }
    if (url === ENGINE_DEFAULTS_URL) return json(BOARD_DEFAULTS);
    if (url === SYZYGY_URL) return json(BOARD_SYZYGY);
    if (url === '/api/agents') return json({ agents: [] });
    if (url.startsWith('/api/coaches')) return json({ coaches: [], resolved: null });
    return json({});
  }));
  vi.stubGlobal('EventSource', class {
    close(): void {}
    addEventListener(): void {}
    removeEventListener(): void {}
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function renderEnginesTabAndChange(control: Control): Promise<void> {
  render(
    <MemoryRouter initialEntries={['/settings/engines']}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
      <LoginPrompt />
    </MemoryRouter>,
  );
  await screen.findByRole('heading', { name: 'Endgame tablebases' });
  expect(control.shown()).toBe(control.boardValue);
  await control.change();
  await waitFor(() => expect(posts).toHaveLength(1));
}

function expectNoFailureShown(): void {
  for (const failure of FAILURES) {
    expect(screen.queryByText(failure)).not.toBeInTheDocument();
  }
}

describe.each(CONTROLS)('$name changed without a login', (control) => {
  it('asks for a login and shows no failure', async () => {
    // The save is waiting on the user, not failed. The regression: no dialog
    // opens and a save failure is shown in its place.
    await renderEnginesTabAndChange(control);

    expect(await screen.findByTestId('login-dialog')).toBeInTheDocument();
    expectNoFailureShown();
  });

  it('shows the board value again, with no failure, when the login is cancelled', async () => {
    // The board never stored the change. The regression: the control stays
    // on the changed value, or a failure appears after Cancel.
    await renderEnginesTabAndChange(control);

    fireEvent.click(await screen.findByTestId('login-cancel'));

    await waitFor(() => expect(control.shown()).toBe(control.boardValue));
    expectNoFailureShown();
    expect(posts).toHaveLength(1);
  });

  it('sends the same change again after the login and shows it', async () => {
    // The regression: no second save, a second save with a different body,
    // or the control dropping back to the old value once the board stored it.
    await renderEnginesTabAndChange(control);

    board = 'signedIn';
    fireEvent.click(await screen.findByTestId('login-submit'));

    await waitFor(() => expect(posts).toHaveLength(2));
    expect(posts.map((p) => p.url)).toEqual([control.url, control.url]);
    expect(posts.map((p) => p.body)).toEqual([control.changedBody, control.changedBody]);
    await waitFor(() => expect(control.shown()).toBe(control.changedValue));
    expectNoFailureShown();
  });
});

describe.each(CONTROLS)('$name when the board fails the save', (control) => {
  it('shows the failure and the board value', async () => {
    // A failure that is not about the login is still shown. The regression:
    // the control stays on a value the board did not store, beside the
    // message saying it was not stored, or a login dialog opens.
    board = 'failing';
    await renderEnginesTabAndChange(control);

    expect(
      await screen.findByText(control.url === SYZYGY_URL ? TABLEBASE_FAILURE : DEFAULTS_FAILURE),
    ).toBeInTheDocument();
    expect(control.shown()).toBe(control.boardValue);
    expect(screen.queryByTestId('login-dialog')).not.toBeInTheDocument();
  });
});
