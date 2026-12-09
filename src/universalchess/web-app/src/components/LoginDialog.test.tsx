// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { LoginDialog } from './LoginDialog';

/**
 * The login dialog has the board check the password and keeps nothing itself;
 * the board answers with an HttpOnly session cookie the page cannot read.
 *
 * How a regression manifests
 * --------------------------
 * The password lands in Web Storage, readable by any script in the page. The
 * dialog reports success before the board accepted, so the caller retries with
 * no session and the user is asked again with no reason given. A refusal and
 * an unreachable board read alike. "Log out" is missing for a signed-in
 * account, or leaves the session open on the board.
 */

const USERNAME = 'tester';
const PASSWORD = 'correct horse';
const INVALID_CREDENTIALS = 'Invalid credentials. Please try again.';
const LOGIN_FAILED = 'Could not sign in. Check the connection to the board and try again.';

type Reply = { status: number; body?: unknown } | 'unreachable';

// What the board answers for each path; a path absent here is unreachable.
let replies: Record<string, Reply>;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  replies = {
    '/api/system/info': { status: 200, body: { username: 'pi' } },
    '/api/auth/session': { status: 200, body: { authenticated: false, username: null } },
  };
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const reply = replies[String(input)] ?? 'unreachable';
    if (reply === 'unreachable') throw new TypeError('Failed to fetch');
    return {
      ok: reply.status >= 200 && reply.status < 300,
      status: reply.status,
      json: async () => reply.body ?? {},
    };
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

function renderDialog() {
  const onSuccess = vi.fn();
  const onClose = vi.fn();
  render(<LoginDialog isOpen onClose={onClose} onSuccess={onSuccess} />);
  return { onSuccess, onClose };
}

function submit(username: string, password: string) {
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: username } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: password } });
  fireEvent.click(screen.getByRole('button', { name: 'Login' }));
}

/** The requests sent to `path`, as their parsed JSON bodies. */
function bodiesSentTo(path: string): unknown[] {
  return fetchMock.mock.calls
    .filter(([url]) => String(url) === path)
    .map(([, init]) => JSON.parse((init as RequestInit).body as string));
}

/** Every value in both Web Storage areas. */
function storedValues(): string[] {
  return [localStorage, sessionStorage].flatMap(storage =>
    Array.from({ length: storage.length }, (_, i) => storage.getItem(storage.key(i)!) ?? ''),
  );
}

describe('LoginDialog', () => {
  it.each([true, false])(
    'signs in with the board, remember=%s, and keeps no credentials in the page',
    async (remember) => {
      // The dialog stored what was typed and reported success unchecked. A
      // regression shows as a stored value, or a remember flag the board never saw.
      replies['/api/auth/login'] = { status: 200, body: { success: true, username: USERNAME } };
      const { onSuccess } = renderDialog();

      const rememberBox = screen.getByLabelText('Remember me on this device');
      expect(rememberBox).toBeChecked();
      if (!remember) fireEvent.click(rememberBox);
      submit(USERNAME, PASSWORD);

      await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1));
      expect(bodiesSentTo('/api/auth/login')).toEqual([
        { username: USERNAME, password: PASSWORD, remember },
      ]);
      expect(storedValues()).toEqual([]);
    },
  );

  it('shows the refusal and stays open when the board refuses the password', async () => {
    // The refusal used to surface only on the caller's retry. A regression
    // calls onSuccess, or closes with no message.
    replies['/api/auth/login'] = { status: 401, body: { success: false } };
    const { onSuccess } = renderDialog();

    submit(USERNAME, 'wrong horse');

    expect(await screen.findByText(INVALID_CREDENTIALS)).toBeInTheDocument();
    expect(onSuccess).not.toHaveBeenCalled();
    expect(storedValues()).toEqual([]);
  });

  it('says the board could not be asked, not that the password is wrong', async () => {
    // /api/auth/login has no reply, so the request fails. A regression shows
    // "Invalid credentials", sending the user to retype a correct password.
    const { onSuccess } = renderDialog();

    submit(USERNAME, PASSWORD);

    expect(await screen.findByText(LOGIN_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(INVALID_CREDENTIALS)).not.toBeInTheDocument();
    expect(onSuccess).not.toHaveBeenCalled();
  });

  it('offers Log out to a signed-in account and ends its session on the board', async () => {
    // The page cannot clear an HttpOnly cookie, so logging out must reach the
    // board. A regression leaves the button missing or sends no logout.
    replies['/api/auth/session'] = { status: 200, body: { authenticated: true, username: USERNAME } };
    replies['/api/auth/logout'] = { status: 200, body: { success: true } };
    renderDialog();

    await waitFor(() => expect(screen.getByLabelText('Username')).toHaveValue(USERNAME));
    fireEvent.click(screen.getByRole('button', { name: 'Log out' }));

    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument(),
    );
    const logoutCalls = fetchMock.mock.calls.filter(([url]) => String(url) === '/api/auth/logout');
    expect(logoutCalls).toHaveLength(1);
    expect((logoutCalls[0][1] as RequestInit).method).toBe('POST');
  });

  it('offers no Log out when nobody is signed in', async () => {
    // A Log out with nothing to end is noise. A regression shows the button,
    // or fills in a name nobody signed in with.
    renderDialog();

    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/auth/session')).toBe(true),
    );
    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Username')).toHaveValue('');
  });
});
