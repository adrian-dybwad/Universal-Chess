import { describe, it, expect, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

/**
 * Runs `public/sw.js` against a fake worker scope and drives its event handlers.
 *
 * The worker must not answer page navigations. When it did (network first,
 * falling back to the stored index.html), a board whose certificate the browser
 * no longer trusted failed the worker's fetch, and the worker served the stored
 * app instead: the browser never showed its certificate warning, every /api and
 * /events request failed, and a hard reload changed nothing. Leaving navigations
 * to the browser lets it show the warning, or its own page when the board is off.
 */

const ORIGIN = 'https://board.test';
const swSource = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), '..', 'public', 'sw.js'),
  'utf-8',
);

type Listener = (event: unknown) => void;

type FakeCache = { addAll: ReturnType<typeof vi.fn>; put: ReturnType<typeof vi.fn> };

/** Load sw.js with the browser globals it reads replaced by recording fakes. */
function loadWorker(networkResponse: Response = new Response('body', { status: 200 })) {
  const listeners = new Map<string, Listener>();
  const cache: FakeCache = {
    addAll: vi.fn().mockResolvedValue(undefined),
    put: vi.fn().mockResolvedValue(undefined),
  };
  const caches = {
    open: vi.fn().mockResolvedValue(cache),
    match: vi.fn().mockResolvedValue(undefined),
    keys: vi.fn().mockResolvedValue([]),
    delete: vi.fn().mockResolvedValue(true),
  };
  const fakeSelf = {
    addEventListener: (type: string, listener: Listener) => listeners.set(type, listener),
    clients: { matchAll: vi.fn().mockResolvedValue([]), claim: vi.fn().mockResolvedValue(undefined) },
    skipWaiting: vi.fn().mockResolvedValue(undefined),
  };
  const fetch = vi.fn().mockImplementation(async () => networkResponse.clone());
  const quietConsole = { log: () => {}, error: () => {} };
  new Function('self', 'caches', 'fetch', 'location', 'console', swSource)(
    fakeSelf,
    caches,
    fetch,
    { origin: ORIGIN },
    quietConsole,
  );
  return { listeners, cache, caches, fetch };
}

/** Dispatch a GET fetch event; resolves with what the worker answered, or undefined. */
async function dispatchFetch(
  worker: ReturnType<typeof loadWorker>,
  path: string,
  mode: RequestMode,
): Promise<Response | undefined> {
  const respondWith = vi.fn();
  worker.listeners.get('fetch')?.({
    request: { url: `${ORIGIN}${path}`, method: 'GET', mode },
    respondWith,
  });
  if (respondWith.mock.calls.length === 0) return undefined;
  return (await respondWith.mock.calls[0][0]) as Response;
}

/** Let the worker's fire-and-forget cache writes run. */
async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const APP_PAGE_PATHS = ['/', '/index.html'];
const NAVIGATION_PATHS = ['/', '/index.html', '/board', '/settings/connectivity'];

describe('service worker page loads', () => {
  it.each(NAVIGATION_PATHS)('leaves the navigation to %s to the browser', async (path) => {
    // Why: a worker answer hides the browser's certificate warning behind a
    // stored app that cannot reach the board. How a regression manifests: the
    // worker calls respondWith for a navigation and a Response comes back here.
    const worker = loadWorker();
    expect(await dispatchFetch(worker, path, 'navigate')).toBeUndefined();
    expect(worker.fetch).not.toHaveBeenCalled();
  });

  it('still answers a hashed build file, so the navigation result is not vacuous', async () => {
    // Why: if the fetch listener were not registered at all (renamed event,
    // harness drift), every navigation test above would pass. How a regression
    // manifests: no Response for /assets/, so the harness stopped exercising
    // the worker's fetch handler.
    const worker = loadWorker();
    const response = await dispatchFetch(worker, '/assets/index-abc123.js', 'no-cors');
    expect(response).toBeInstanceOf(Response);
    expect(worker.fetch).toHaveBeenCalledTimes(1);
  });

  it('does not store the app page at install', async () => {
    // Why: no navigation reads a stored index.html any more, so storing one only
    // keeps a stale copy on the device. How a regression manifests: '/' or
    // '/index.html' appears in the list given to cache.addAll.
    const worker = loadWorker();
    const waits: Promise<unknown>[] = [];
    worker.listeners.get('install')?.({ waitUntil: (p: Promise<unknown>) => waits.push(p) });
    await Promise.all(waits);
    expect(worker.cache.addAll).toHaveBeenCalledTimes(1);
    const precached = worker.cache.addAll.mock.calls[0][0] as string[];
    expect(precached.length).toBeGreaterThan(0);
    expect(precached.filter((path) => APP_PAGE_PATHS.includes(path))).toEqual([]);
  });

  it.each(APP_PAGE_PATHS)('does not store %s fetched by a script', async (path) => {
    // Why: same as the install list; a script fetching the page must not put a
    // copy back. How a regression manifests: cache.put is called for the path.
    const worker = loadWorker();
    expect(await dispatchFetch(worker, path, 'cors')).toBeInstanceOf(Response);
    await settle();
    expect(worker.cache.put).not.toHaveBeenCalled();
  });

  it('still stores a stylesheet fetched from the network', async () => {
    // Why: guards the previous test against passing because nothing is ever
    // stored. How a regression manifests: cache.put is not called for a .css
    // file, so the harness is not reaching the caching branch.
    const worker = loadWorker();
    await dispatchFetch(worker, '/theme.css', 'no-cors');
    await settle();
    expect(worker.cache.put).toHaveBeenCalledTimes(1);
  });
});
