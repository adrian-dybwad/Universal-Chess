/**
 * API URL management for PWA.
 * 
 * The API URL is stored in localStorage and defaults to the configured API target
 * when first installed. This allows the PWA to remember which chess board
 * it was installed from, while also allowing users to change it.
 */

// Injected by Vite at build time - the actual API target URL
declare const __API_TARGET__: string;

const API_URL_KEY = 'universal-chess-api-url';

/**
 * Validate and normalize an API base URL.
 *
 * The stored API URL originates from localStorage / user input, both of which
 * are untrusted DOM-text sources. This base URL flows into every `fetch()` call
 * and into `<img src>` attributes, so it must be constrained to a well-formed
 * http(s) origin before use. Rebuilding the string from the parsed `URL`
 * components (rather than returning the raw input) guarantees that only a
 * sanitized origin+path can reach those sinks -- a `javascript:`/`data:` URL,
 * a malformed string, or anything carrying markup can never pass through.
 *
 * @returns the normalized `origin + pathname` (trailing slash stripped), or
 *          `null` if the input is not a valid http(s) URL.
 */
export function sanitizeApiUrl(raw: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    // new URL() throws TypeError on malformed input; treat as invalid.
    return null;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return null;
  }
  return `${parsed.origin}${parsed.pathname}`.replace(/\/+$/, '');
}

/**
 * Get the default API URL.
 * In development, this is the Vite proxy target (e.g., http://dgt.local).
 * In production, this is the origin the app was served from.
 */
export function getDefaultApiUrl(): string {
  // Use the build-time configured API target if available
  if (typeof __API_TARGET__ !== 'undefined' && __API_TARGET__) {
    return __API_TARGET__;
  }
  // Fallback to current origin (production PWA)
  return window.location.origin;
}

/**
 * Get the stored API URL, or the default if not set.
 * On first access (PWA install), stores the default API URL.
 * 
 * If the stored value is localhost but we have a configured API target,
 * we update to use the configured target (handles dev mode correctly).
 */
export function getApiUrl(): string {
  const stored = localStorage.getItem(API_URL_KEY);
  const defaultUrl = getDefaultApiUrl();
  
  if (stored) {
    const safe = sanitizeApiUrl(stored);
    if (!safe) {
      // Stored value is malformed or non-http(s) (corrupted or tampered).
      // Discard it and fall back to the trusted default so a bad value can
      // never reach fetch()/<img src>.
      localStorage.setItem(API_URL_KEY, defaultUrl);
      return defaultUrl;
    }

    // If stored is localhost but we have a real API target configured,
    // update to use the configured target
    const isStoredLocalhost = safe.includes('localhost') || safe.includes('127.0.0.1');
    const isDefaultNotLocalhost = !defaultUrl.includes('localhost') && !defaultUrl.includes('127.0.0.1');

    if (isStoredLocalhost && isDefaultNotLocalhost) {
      // User likely ran in dev mode first, now has proper config
      localStorage.setItem(API_URL_KEY, defaultUrl);
      return defaultUrl;
    }

    return safe;
  }
  
  // First time - save the default API URL
  localStorage.setItem(API_URL_KEY, defaultUrl);
  return defaultUrl;
}

/**
 * Set a new API URL.
 *
 * @throws Error if `url` is not a valid http(s) URL. Callers that accept user
 *         input should validate first (see `sanitizeApiUrl`) and surface the
 *         error to the user rather than letting it propagate.
 */
export function setApiUrl(url: string): void {
  const safe = sanitizeApiUrl(url);
  if (!safe) {
    throw new Error('Invalid API URL: must be a valid http(s) URL');
  }
  localStorage.setItem(API_URL_KEY, safe);
}

/**
 * Check if a custom API URL has been set (different from current origin).
 */
export function hasCustomApiUrl(): boolean {
  const stored = localStorage.getItem(API_URL_KEY);
  return stored !== null && stored !== window.location.origin;
}

/**
 * Reset API URL to default (configured API target or current origin).
 */
export function resetApiUrl(): void {
  localStorage.setItem(API_URL_KEY, getDefaultApiUrl());
}

/**
 * Check if we're in development mode (running on localhost with Vite proxy).
 */
export function isDevMode(): boolean {
  const hostname = window.location.hostname;
  return hostname === 'localhost' || hostname === '127.0.0.1';
}

/**
 * Build a full URL for an API endpoint.
 * In development mode, returns the path as-is for Vite proxy.
 * In production PWA with a different origin, returns the full URL.
 */
export function buildApiUrl(path: string): string {
  // In dev mode, always use relative paths to go through Vite proxy
  if (isDevMode()) {
    return path;
  }
  
  const apiUrl = getApiUrl();
  const currentOrigin = window.location.origin;
  
  // If API URL is the same as current origin, use relative paths
  if (apiUrl === currentOrigin) {
    return path;
  }
  
  // Different origin - build full URL
  return `${apiUrl}${path}`;
}

/**
 * Check if we're using a cross-origin API.
 * In dev mode, we use the proxy so it's not cross-origin.
 */
export function isCrossOriginApi(): boolean {
  if (isDevMode()) {
    return false;
  }
  return getApiUrl() !== window.location.origin;
}

// Where versions before login sessions kept base64 "username:password": in
// localStorage for "Remember me", in sessionStorage for one tab. Only erased.
const LEGACY_REMEMBERED_CREDENTIALS_KEY = 'universal-chess-auth';
const LEGACY_TAB_CREDENTIALS_KEY = 'universal-chess-auth-session';

/**
 * Erase the account password an earlier version stored in Web Storage.
 *
 * Any script in the page could read it there, and it is the board's Linux
 * account. Called once at startup, so updating the app takes it off the device.
 */
export function eraseLegacyStoredCredentials(): void {
  localStorage.removeItem(LEGACY_REMEMBERED_CREDENTIALS_KEY);
  sessionStorage.removeItem(LEGACY_TAB_CREDENTIALS_KEY);
}

/**
 * Fetch wrapper that automatically uses the correct API URL.
 *
 * A route behind the board's login is signed in by the session cookie, which
 * the browser attaches by itself; the page holds no credentials to send.
 */
export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const url = buildApiUrl(path);
  const options: RequestInit = { ...init };

  // Add CORS mode for cross-origin requests
  if (isCrossOriginApi()) {
    options.mode = 'cors';
    options.credentials = 'include';
  }

  return fetch(url, options);
}

/** How a login attempt ended: only `refused` means the password was wrong. */
export type LoginOutcome = 'signed-in' | 'refused' | 'failed';

/**
 * Ask the board to check the account password and open a login session.
 *
 * The board answers with the session in an HttpOnly cookie, which page scripts
 * cannot read, so nothing is kept here. `remember` keeps the session across
 * browser restarts; without it the session ends with the browser.
 */
export async function logIn(username: string, password: string, remember: boolean): Promise<LoginOutcome> {
  let response: Response;
  try {
    response = await apiFetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, remember }),
    });
  } catch {
    return 'failed';
  }
  if (response.ok) return 'signed-in';
  return response.status === 401 ? 'refused' : 'failed';
}

/**
 * End this browser's login session on the board. Resolves whether it ended.
 *
 * The cookie is HttpOnly, so only the board can clear it.
 */
export async function logOut(): Promise<boolean> {
  try {
    const response = await apiFetch('/api/auth/logout', { method: 'POST' });
    return response.ok;
  } catch {
    return false;
  }
}

/** The board's account of this browser's login session. */
export interface LoginSession {
  authenticated: boolean;
  username: string | null;
}

/**
 * Ask the board whether this browser is signed in, and as whom.
 *
 * Resolves null when the board did not say, which callers must not read as
 * signed out.
 */
export async function fetchLoginSession(): Promise<LoginSession | null> {
  try {
    const response = await apiFetch('/api/auth/session');
    if (!response.ok) return null;
    const session = await response.json();
    return { authenticated: session.authenticated === true, username: session.username ?? null };
  } catch {
    return null;
  }
}

