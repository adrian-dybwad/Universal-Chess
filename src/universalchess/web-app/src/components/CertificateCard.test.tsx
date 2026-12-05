// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { CertificateCard } from './CertificateCard';
import { clearCredentials, storeCredentials } from '../utils/api';

/**
 * Guards the System-tab certificate card: the opt-in router DNS suffix and the
 * reissue (rotate) action.
 *
 * Both replace the certificate every phone and computer has installed, so each
 * must be confirmed, must send credentials, and -- once the board has issued
 * the new certificate -- must take this browser to the plain-HTTP install page,
 * because its HTTPS page stops loading the moment the board serves a
 * certificate it has not installed.
 */

const BOARD_API_URL = 'https://dgtcentaur.local';
const INSTALL_ADDRESS = 'http://dgtcentaur.local';
const INSTALL_URL = `${INSTALL_ADDRESS}/`;
const FINGERPRINT = 'AB:CD:EF';
const STORED_CREDENTIALS = 'dGVzdGVyOnNlY3JldA==';

let apiUrl = BOARD_API_URL;
vi.mock('../utils/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/api')>()),
  getApiUrl: () => apiUrl,
}));

interface CertificatePayload {
  hostname: string;
  names: string[];
  sha256_display: string;
  not_after: string;
  router_suffix: string;
  suggested_router_suffix: string;
  bridge_active: boolean;
}

function certificatePayload(overrides: Partial<CertificatePayload> = {}): CertificatePayload {
  return {
    hostname: 'dgtcentaur',
    names: ['dgtcentaur.local', 'dgtcentaur'],
    sha256_display: FINGERPRINT,
    not_after: '2029-03-10T12:00:00+00:00',
    router_suffix: '',
    suggested_router_suffix: '',
    bridge_active: false,
    ...overrides,
  };
}

interface JsonResponseLike {
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
}

function jsonResponse(body: unknown, status = 200): JsonResponseLike {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

interface PostRecord { url: string; body: unknown; authorization: string | undefined }
let posts: PostRecord[] = [];
let certificate: CertificatePayload;
let postResponse: JsonResponseLike;
let assign: ReturnType<typeof vi.fn>;
let confirmAnswer: boolean;

beforeEach(() => {
  apiUrl = BOARD_API_URL;
  storeCredentials(STORED_CREDENTIALS);
  posts = [];
  certificate = certificatePayload();
  postResponse = jsonResponse({ success: true, replaced: true });
  confirmAnswer = true;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase();
    if (method === 'GET' && url === '/api/tls/certificate') return jsonResponse(certificate);
    if (method === 'POST') {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      posts.push({
        url,
        body: init?.body ? JSON.parse(init.body as string) : null,
        authorization: headers.Authorization,
      });
      return postResponse;
    }
    return jsonResponse({}, 404);
  }));
  vi.stubGlobal('confirm', vi.fn(() => confirmAnswer));
  assign = vi.fn();
  vi.stubGlobal('location', { ...window.location, assign });
});

afterEach(() => {
  cleanup();
  clearCredentials();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function suffixInput(): HTMLInputElement {
  return screen.getByLabelText(/router dns suffix/i) as HTMLInputElement;
}

function saveButton(): HTMLButtonElement {
  return screen.getByRole('button', { name: /^save$/i }) as HTMLButtonElement;
}

function reissueButton(): HTMLButtonElement {
  return screen.getByRole('button', { name: /reissue certificate/i }) as HTMLButtonElement;
}

async function renderLoaded(): Promise<void> {
  render(<CertificateCard />);
  await screen.findByText(FINGERPRINT);
}

describe('CertificateCard readout', () => {
  it('shows the names, fingerprint and expiry the board reports', async () => {
    // The card is where an owner checks what the certificate covers before
    // changing it. A regression drops a field, so the reader cannot tell which
    // names a reinstall will cover or which certificate is current.
    await renderLoaded();

    expect(screen.getByText('dgtcentaur.local, dgtcentaur')).toBeInTheDocument();
    expect(screen.getByText(FINGERPRINT)).toBeInTheDocument();
    expect(screen.getByText(/2029/)).toBeInTheDocument();
  });

  it('lets the fingerprint wrap only between bytes', async () => {
    // word-break: break-all let the browser split the fingerprint anywhere,
    // leaving its last character alone on a line. A regression brings
    // break-all back, or drops the break opportunity after a colon (that byte
    // boundary can no longer wrap) or adds one inside a byte.
    await renderLoaded();

    const fingerprint = screen.getByText(FINGERPRINT);
    expect(fingerprint.innerHTML).toBe('AB:<wbr>CD:<wbr>EF');
    expect(fingerprint.style.wordBreak).toBe('');
  });

  it('names the plain-HTTP address other devices open to install the certificate', async () => {
    // Settings is read over HTTPS, so this browser already has the
    // certificate; "Install it on this device" pointed it at the install page
    // it does not need, at an address that differs from the HTTPS root it is
    // on. A regression brings back the this-device link, or drops the address
    // another phone or computer has to open.
    await renderLoaded();

    const link = screen.getByRole('link', { name: INSTALL_ADDRESS });
    expect(link).toHaveAttribute('href', INSTALL_URL);
    expect(link.closest('p')).toHaveTextContent(
      `To install it on another phone or computer, open ${INSTALL_ADDRESS} on it.`,
    );
    expect(screen.queryByText(/on this device/i)).not.toBeInTheDocument();
  });

  it('names no install address on a board reached over plain HTTP', async () => {
    // Without HTTPS there is no certificate to install and no install page to
    // name; the address would send another device to the app instead. A
    // regression shows a link to the board's root as if it were the install
    // page.
    apiUrl = 'http://dgtcentaur.local';
    await renderLoaded();

    expect(screen.queryByText(/another phone or computer/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it.each([
    ['an empty object', {}],
    ['names that are not a list', { ...certificatePayload(), names: 'dgtcentaur.local' }],
    ['a missing suffix', { ...certificatePayload(), router_suffix: undefined }],
  ])('says the certificate is unavailable when the board answers with %s', async (_name, body) => {
    // A board on older firmware, or a proxy in front of it, can answer 200 with
    // a body that is not this endpoint's. The card read fields off it directly
    // and crashed the whole System tab ("reading 'trim'"). Manifests as a
    // thrown render error instead of the unavailable notice.
    certificate = body as CertificatePayload;
    render(<CertificateCard />);

    expect(await screen.findByText(/could not be read/i)).toBeInTheDocument();
  });

  it('prefills the router suggestion without saving it', async () => {
    // The suffix is opt-in: the router's DHCP domain is offered, never applied
    // until the owner saves. A regression either loses the suggestion (empty
    // field) or posts it on load, reissuing the certificate behind the owner.
    certificate = certificatePayload({ suggested_router_suffix: 'lan' });
    await renderLoaded();

    expect(suffixInput().value).toBe('lan');
    expect(screen.getByText(/suggested by your router/i)).toBeInTheDocument();
    expect(screen.getByText(/dgtcentaur\.lan/)).toBeInTheDocument();
    expect(saveButton()).toBeEnabled();
    expect(posts).toEqual([]);
  });

  it('keeps Save disabled until the saved suffix is edited', async () => {
    // Saving the current suffix changes nothing; an enabled button invites a
    // confirmation dialog about reinstalling for no change. A regression shows
    // Save enabled with the saved value, or the saved value not shown.
    certificate = certificatePayload({ router_suffix: 'lan', suggested_router_suffix: 'fritz.box' });
    await renderLoaded();

    expect(suffixInput().value).toBe('lan');
    expect(saveButton()).toBeDisabled();
    fireEvent.change(suffixInput(), { target: { value: 'home.arpa' } });
    expect(saveButton()).toBeEnabled();
  });
});

describe('CertificateCard changes', () => {
  it('saves the suffix after confirmation and sends this browser to the install page', async () => {
    // The full path: confirm, authenticated POST of the typed value, then the
    // install page, because this browser no longer trusts the board. A
    // regression skips the confirmation, sends no credentials, posts a
    // different value, or leaves the browser on a page that stops loading.
    await renderLoaded();
    fireEvent.change(suffixInput(), { target: { value: 'lan' } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(assign).toHaveBeenCalledWith(INSTALL_URL));
    expect(window.confirm).toHaveBeenCalledTimes(1);
    expect(posts).toEqual([
      { url: '/api/tls/router-suffix', body: { router_suffix: 'lan' }, authorization: `Basic ${STORED_CREDENTIALS}` },
    ]);
  });

  it('clears the suffix by saving an empty field', async () => {
    // Clearing is how a board moved off a router-named network drops the name.
    // A regression refuses the empty value client-side or posts something else.
    certificate = certificatePayload({ router_suffix: 'lan' });
    await renderLoaded();
    fireEvent.change(suffixInput(), { target: { value: '' } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].body).toEqual({ router_suffix: '' });
  });

  it('reissues after confirmation and sends this browser to the install page', async () => {
    // Rotation is the destructive action; it must be confirmed, authenticated,
    // and followed by the install page. A regression posts without asking,
    // without credentials, or strands the browser.
    await renderLoaded();
    fireEvent.click(reissueButton());

    await waitFor(() => expect(assign).toHaveBeenCalledWith(INSTALL_URL));
    expect(window.confirm).toHaveBeenCalledTimes(1);
    expect(posts.map((p) => [p.url, Boolean(p.authorization)])).toEqual([['/api/tls/reissue', true]]);
  });

  it.each([
    ['save', () => { fireEvent.change(suffixInput(), { target: { value: 'lan' } }); fireEvent.click(saveButton()); }],
    ['reissue', () => fireEvent.click(reissueButton())],
  ])('sends nothing when the %s confirmation is declined', async (_name, act) => {
    // Declining is the owner choosing not to make every device reinstall. A
    // regression posts anyway.
    confirmAnswer = false;
    await renderLoaded();
    act();

    await waitFor(() => expect(window.confirm).toHaveBeenCalledTimes(1));
    expect(posts).toEqual([]);
    expect(assign).not.toHaveBeenCalled();
  });

  it('stays on the page when the board kept its certificate', async () => {
    // `replaced: false` means the typed suffix normalised to the saved one; no
    // device needs to reinstall. A regression sends the browser to the install
    // page for a certificate that did not change.
    certificate = certificatePayload({ router_suffix: 'lan' });
    postResponse = jsonResponse({ success: true, replaced: false });
    await renderLoaded();
    fireEvent.change(suffixInput(), { target: { value: ' LAN ' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText(/already has this suffix/i)).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });

  it('asks for a login when the board answers 401', async () => {
    // Both endpoints require authentication. A regression treats the 401 as a
    // generic failure and never offers the login that would let it succeed.
    postResponse = jsonResponse({ error: 'Authentication required' }, 401);
    await renderLoaded();
    fireEvent.click(reissueButton());

    expect(await screen.findByText(/authentication required/i)).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });

  it.each([
    [400, /enter a domain such as lan or fritz\.box/i],
    [409, /switch this board to its new certificate/i],
    [504, /did not issue the new certificate in time/i],
    [500, /could not be changed/i],
  ])('explains a %i answer in the reader\'s language', async (status, message) => {
    // The board's error strings are English diagnostics; the card maps each
    // status to its own translated message. A regression shows a generic or
    // English-only message, or redirects despite the failure.
    postResponse = jsonResponse({ success: false, error: 'diagnostic' }, status);
    await renderLoaded();
    fireEvent.change(suffixInput(), { target: { value: 'lan' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });

  it('disables both changes during the bridge and says why', async () => {
    // During the bridge the board refuses both (409). Offering the buttons
    // would invite a confirmation that can only fail. A regression leaves a
    // control enabled or omits the explanation.
    certificate = certificatePayload({ bridge_active: true });
    await renderLoaded();

    expect(screen.getByText(/switch this board to its new certificate/i)).toBeInTheDocument();
    expect(suffixInput()).toBeDisabled();
    expect(saveButton()).toBeDisabled();
    expect(reissueButton()).toBeDisabled();
  });

  it('refreshes in place on a plain-HTTP board instead of redirecting', async () => {
    // Over HTTP no certificate is in use, so there is no install page to send
    // the browser to. A regression navigates away anyway.
    apiUrl = 'http://dgtcentaur.local';
    await renderLoaded();
    fireEvent.click(reissueButton());

    expect(await screen.findByText(/certificate updated/i)).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });
});
