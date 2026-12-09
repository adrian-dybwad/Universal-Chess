// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { Settings } from './Settings';
import { LoginPrompt } from '../components/LoginPrompt';
import { __resetLiveStatus } from '../stores/liveStatusStore';
import menuSchemaFixture from '../test/fixtures/menuSchema';

/**
 * The Centaur SD-image upload is signed in by the board's session cookie.
 *
 * Why these tests exist
 * ---------------------
 * The upload used to send the stored password in an Authorization header, and
 * skipped the upload when none was stored. The page now holds no credentials,
 * so it asks the board whether this browser is signed in before sending an
 * image of about 200 MB that the board would only refuse.
 *
 * How a regression manifests
 * --------------------------
 * A signed-out browser sends the whole image before the login dialog appears,
 * or the login never leads to the upload. An Authorization header on the
 * upload means a credential is held in the page again.
 */

vi.mock('../components/LoginDialog', () => ({
  LoginDialog: ({ isOpen, onSuccess }: { isOpen: boolean; onSuccess: () => void }) =>
    isOpen ? <button data-testid="login-submit" onClick={onSuccess}>login</button> : null,
}));

const IMPORT_URL = '/api/system/import-centaur';

/** Records what the page does with each XMLHttpRequest; never answers. */
class FakeXhr {
  static opened: FakeXhr[] = [];
  method = '';
  url = '';
  headers: Record<string, string> = {};
  sent = false;
  withCredentials = false;
  upload = { onprogress: null as unknown };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
    FakeXhr.opened.push(this);
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send() {
    this.sent = true;
  }
}

class MockEventSource {
  url: string;
  constructor(url: string) { this.url = url; }
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

function jsonResponse(body: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) };
}

/** Stub the board; `board.signedIn` is what /api/auth/session reports. */
function mockBoard(signedIn: boolean) {
  const board = { signedIn };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/auth/session') {
      return jsonResponse({ authenticated: board.signedIn, username: board.signedIn ? 'tester' : null });
    }
    if (url === '/api/menu-schema') return jsonResponse(menuSchemaFixture);
    return jsonResponse({});
  }));
  vi.stubGlobal('EventSource', MockEventSource);
  vi.stubGlobal('XMLHttpRequest', FakeXhr);
  return board;
}

function renderCentaurTab() {
  return render(
    <MemoryRouter initialEntries={['/settings/centaur']}>
      <Routes>
        <Route path="/settings/:tab" element={<Settings />} />
      </Routes>
      <LoginPrompt />
    </MemoryRouter>,
  );
}

async function chooseImage(container: HTMLElement) {
  await screen.findByRole('button', { name: /upload/i });
  const input = container.querySelector('input[type="file"][accept=".gz"]');
  if (!(input instanceof HTMLInputElement)) throw new Error('SD image input not found');
  const image = new File(['image'], 'centaur-sd.img.gz', { type: 'application/gzip' });
  fireEvent.change(input, { target: { files: [image] } });
}

const importUploads = () => FakeXhr.opened.filter(x => x.url === IMPORT_URL);

beforeEach(() => {
  FakeXhr.opened = [];
  __resetLiveStatus();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  __resetLiveStatus();
});

describe('Centaur SD image upload', () => {
  it('asks a signed-out browser to log in before sending the image, then sends it', async () => {
    // A regression opens the upload before the dialog, or never after the login.
    const board = mockBoard(false);
    const { container } = renderCentaurTab();

    await chooseImage(container);

    const login = await screen.findByTestId('login-submit');
    expect(importUploads()).toEqual([]);

    board.signedIn = true;
    fireEvent.click(login);

    await waitFor(() => expect(importUploads()).toHaveLength(1));
    expect(importUploads()[0].sent).toBe(true);
  });

  it('sends the image from a signed-in browser with no credential in the request', async () => {
    // A regression sets an Authorization header, which means the page is
    // holding a credential again, or asks a signed-in user to log in.
    mockBoard(true);
    const { container } = renderCentaurTab();

    await chooseImage(container);

    await waitFor(() => expect(importUploads()).toHaveLength(1));
    const [upload] = importUploads();
    expect(upload.method).toBe('POST');
    expect(upload.sent).toBe(true);
    expect(upload.headers).toEqual({});
    expect(screen.queryByTestId('login-submit')).not.toBeInTheDocument();
  });
});
