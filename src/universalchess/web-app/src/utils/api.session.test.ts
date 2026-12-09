// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { eraseLegacyStoredCredentials, fetchLoginSession, logIn, logOut } from './api';

/**
 * The board signs the page in with an HttpOnly session cookie, so the page
 * holds no credentials. These functions are the page's whole view of a login.
 *
 * How a regression manifests
 * --------------------------
 * The password, or anything derived from it, appears in Web Storage where a
 * script in the page can read it. Credentials an earlier version stored stay
 * there after the update. A refusal and an unreachable board read alike, so
 * the dialog says "invalid credentials" about a network fault. An unknown
 * session reads as "signed out", which the dialog would act on.
 */

const LEGACY_REMEMBERED_KEY = 'universal-chess-auth';
const LEGACY_TAB_KEY = 'universal-chess-auth-session';
const UNRELATED_KEY = 'unrelated-setting';
const USERNAME = 'tester';
const PASSWORD = 'correct horse';

let fetchMock: ReturnType<typeof vi.fn>;

function answer(status: number, body: unknown = {}) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

/** Every value in both Web Storage areas. */
function storedValues(): string[] {
  return [localStorage, sessionStorage].flatMap(storage =>
    Array.from({ length: storage.length }, (_, i) => storage.getItem(storage.key(i)!) ?? ''),
  );
}

describe('eraseLegacyStoredCredentials', () => {
  it('removes the credentials an earlier version stored and nothing else', () => {
    // An update must take the stored password off the device, not only stop using it.
    localStorage.setItem(LEGACY_REMEMBERED_KEY, btoa(`${USERNAME}:${PASSWORD}`));
    sessionStorage.setItem(LEGACY_TAB_KEY, btoa(`${USERNAME}:${PASSWORD}`));
    localStorage.setItem(UNRELATED_KEY, 'de');

    eraseLegacyStoredCredentials();

    expect(localStorage.getItem(LEGACY_REMEMBERED_KEY)).toBeNull();
    expect(sessionStorage.getItem(LEGACY_TAB_KEY)).toBeNull();
    expect(storedValues()).toEqual(['de']);
  });
});

describe('logIn', () => {
  it('sends the credentials once, to the login route, and keeps none of them', async () => {
    fetchMock.mockResolvedValue(answer(200, { success: true, username: USERNAME }));

    await logIn(USERNAME, PASSWORD, true);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/auth/login');
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({ 'Content-Type': 'application/json' });
    expect(JSON.parse(init.body)).toEqual({ username: USERNAME, password: PASSWORD, remember: true });
    expect(storedValues()).toEqual([]);
  });

  it.each([
    { name: 'accepted', reply: () => Promise.resolve(answer(200)), outcome: 'signed-in' },
    { name: 'refused', reply: () => Promise.resolve(answer(401)), outcome: 'refused' },
    { name: 'server error', reply: () => Promise.resolve(answer(500)), outcome: 'failed' },
    { name: 'unreachable', reply: () => Promise.reject(new TypeError('Failed to fetch')), outcome: 'failed' },
  ])('answers $outcome when the board is $name', async ({ reply, outcome }) => {
    // Only a 401 means the password is wrong; anything else must not say so.
    fetchMock.mockImplementation(reply);

    expect(await logIn(USERNAME, PASSWORD, false)).toBe(outcome);
  });
});

describe('logOut', () => {
  it('asks the board to end the session', async () => {
    // The cookie is HttpOnly, so only the board can end the session.
    fetchMock.mockResolvedValue(answer(200, { success: true }));

    await logOut();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/auth/logout');
    expect(init.method).toBe('POST');
  });
});

describe('fetchLoginSession', () => {
  it.each([
    { authenticated: true, username: USERNAME },
    { authenticated: false, username: null },
  ])('reports the session the board describes: %o', async (session) => {
    // The page cannot read the cookie, so the board is the only source.
    fetchMock.mockResolvedValue(answer(200, session));

    expect(await fetchLoginSession()).toEqual(session);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/auth/session');
  });

  it.each([
    { name: 'a server error', reply: () => Promise.resolve(answer(500)) },
    { name: 'no answer', reply: () => Promise.reject(new TypeError('Failed to fetch')) },
  ])('reports no session state, not "signed out", after $name', async ({ reply }) => {
    // "Signed out" would be a guess the dialog acts on.
    fetchMock.mockImplementation(reply);

    expect(await fetchLoginSession()).toBeNull();
  });
});
