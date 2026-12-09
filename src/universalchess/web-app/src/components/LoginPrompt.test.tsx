// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { useCallback, useEffect, useState } from 'react';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Link, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { LoginPrompt } from './LoginPrompt';
import { useLoginRetry } from './useLoginRetry';

/**
 * The app's one login dialog, shared by every page.
 *
 * A page that cannot show what it is for without a login asks for one as it
 * loads, instead of leaving a Login button for the user to discover. Several
 * reads on one page can be refused together -- the Lichess tab reads the
 * accounts, the ongoing games and the challenges -- so they share one dialog,
 * and one login re-runs all of them.
 *
 * How a regression manifests
 * --------------------------
 * - A dialog per refused read stacks two or more dialogs on the page.
 * - A read left out of the replay stays on its Login button after the login.
 * - A request kept after Cancel runs at a later login given for something else.
 * - A page that reopens the dialog after Cancel keeps covering itself every
 *   time it reads again; one that never reopens it after Cancel stays signed out
 *   on every page after it.
 */

vi.mock('./LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess, onClose }: { isOpen: boolean; onSuccess: () => void; onClose: () => void }) =>
    isOpen ? (
      <div data-testid="login-dialog">
        <button data-testid="login-submit" onClick={onSuccess}>login</button>
        <button data-testid="login-cancel" onClick={onClose}>cancel</button>
      </div>
    ) : null,
}));

const ACCOUNTS_URL = '/api/accounts';
const GAMES_URL = '/api/games';
const SAVE_URL = '/api/settings';
const DELETE_URL = '/api/accounts/lichess/alice/delete';

// Each URL's status; a URL absent here answers 200.
let statuses: Record<string, number>;
let fetchMock: ReturnType<typeof vi.fn>;

function requestsTo(url: string): unknown[] {
  return fetchMock.mock.calls.filter(([requested]) => String(requested) === url);
}

beforeEach(() => {
  statuses = {};
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const status = statuses[String(input)] ?? 200;
    return { ok: status === 200, status, json: async () => ({}) };
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

/** Reads `url` as it mounts, the way a page loads what it shows. */
function PageRead({ url }: { url: string }) {
  const { requireLoginToLoad } = useLoginRetry();
  const [state, setState] = useState('loading');
  const load = useCallback(async function runLoad() {
    const response = await fetch(url);
    if (requireLoginToLoad(response, runLoad)) {
      setState('unauthorized');
      return;
    }
    setState('ready');
  }, [url, requireLoginToLoad]);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <>
      <p>{`${url} ${state}`}</p>
      <button onClick={() => void load()}>{`Retry ${url}`}</button>
    </>
  );
}

/** Posts to `url` when its button is pressed, the way a page saves a change. */
function PageAction({ url, label }: { url: string; label: string }) {
  const { requireLogin } = useLoginRetry();
  const submit = useCallback(async function runSubmit() {
    const response = await fetch(url, { method: 'POST' });
    requireLogin(response, runSubmit);
  }, [url, requireLogin]);
  return <button onClick={() => void submit()}>{label}</button>;
}

function renderPages() {
  return render(
    <MemoryRouter initialEntries={['/one']}>
      <Routes>
        <Route
          path="/one"
          element={
            <>
              <PageRead url={ACCOUNTS_URL} />
              <PageRead url={GAMES_URL} />
              <PageAction url={SAVE_URL} label="Save" />
              <PageAction url={DELETE_URL} label="Delete" />
              <Link to="/two">Two</Link>
            </>
          }
        />
        <Route path="/two" element={<PageRead url={GAMES_URL} />} />
      </Routes>
      <LoginPrompt />
    </MemoryRouter>,
  );
}

describe('LoginPrompt', () => {
  it('opens one dialog for every read the board refused on a page, and re-reads each after the login', async () => {
    // Two reads refused as the page opens: the user is asked once, unprompted,
    // and both fill in from that one login.
    statuses[ACCOUNTS_URL] = 401;
    statuses[GAMES_URL] = 401;
    renderPages();

    expect(await screen.findByText(`${ACCOUNTS_URL} unauthorized`)).toBeInTheDocument();
    expect(await screen.findByText(`${GAMES_URL} unauthorized`)).toBeInTheDocument();
    // Both refusals are in before this count, so a dialog per read would be two.
    expect(screen.getAllByTestId('login-dialog')).toHaveLength(1);

    statuses = {};
    fireEvent.click(screen.getByTestId('login-submit'));

    expect(await screen.findByText(`${ACCOUNTS_URL} ready`)).toBeInTheDocument();
    expect(await screen.findByText(`${GAMES_URL} ready`)).toBeInTheDocument();
    expect(screen.queryByTestId('login-dialog')).not.toBeInTheDocument();
    expect(requestsTo(ACCOUNTS_URL)).toHaveLength(2);
    expect(requestsTo(GAMES_URL)).toHaveLength(2);
  });

  it('runs only the request a login was given for, after an earlier dialog was cancelled', async () => {
    // Delete is refused and the user cancels; Save is refused later and the user
    // logs in for it. Sending Delete as well would act without permission.
    statuses[DELETE_URL] = 401;
    statuses[SAVE_URL] = 401;
    renderPages();
    await screen.findByText(`${ACCOUNTS_URL} ready`);

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    fireEvent.click(await screen.findByTestId('login-cancel'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    statuses = {};
    fireEvent.click(await screen.findByTestId('login-submit'));

    await waitFor(() => expect(requestsTo(SAVE_URL)).toHaveLength(2));
    expect(requestsTo(DELETE_URL)).toHaveLength(1);
  });

  it('does not reopen the dialog for a read refused again on the page where it was cancelled', async () => {
    // A Retry, or a reconnect, reads again on a page the user chose to view
    // signed out; that page keeps its Login button instead.
    statuses[ACCOUNTS_URL] = 401;
    renderPages();
    fireEvent.click(await screen.findByTestId('login-cancel'));

    fireEvent.click(screen.getByRole('button', { name: `Retry ${ACCOUNTS_URL}` }));

    await waitFor(() => expect(requestsTo(ACCOUNTS_URL)).toHaveLength(2));
    expect(await screen.findByText(`${ACCOUNTS_URL} unauthorized`)).toBeInTheDocument();
    expect(screen.queryByTestId('login-dialog')).not.toBeInTheDocument();
  });

  it('still asks when a button needs a login on the page where the dialog was cancelled', async () => {
    // Pressing a button is asking for the login; Cancel on the page's reads
    // must not swallow the press without a word.
    statuses[ACCOUNTS_URL] = 401;
    statuses[SAVE_URL] = 401;
    renderPages();
    fireEvent.click(await screen.findByTestId('login-cancel'));

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByTestId('login-dialog')).toBeInTheDocument();
  });

  it('asks again for a read refused on the next page after the dialog was cancelled', async () => {
    // Cancel answers for the page it was given on. Carrying it to the next page
    // would leave every page after it signed out with no dialog.
    statuses[ACCOUNTS_URL] = 401;
    renderPages();
    fireEvent.click(await screen.findByTestId('login-cancel'));

    statuses[GAMES_URL] = 401;
    fireEvent.click(screen.getByRole('link', { name: 'Two' }));

    expect(await screen.findByTestId('login-dialog')).toBeInTheDocument();
  });
});
