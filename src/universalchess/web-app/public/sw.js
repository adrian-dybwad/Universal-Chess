// Service Worker for Universal Chess PWA
// Cache version. scripts/lib/web-build-hash.sh replaces the placeholder with
// the build id, a hash of the built files, so it changes only when they do.
const CACHE_VERSION = '__BUILD_ID__';
const CACHE_NAME = `universal-chess-${CACHE_VERSION}`;

// Assets to cache on install.
//
// cache.addAll() below is atomic: a single entry that 404s rejects the whole
// install, so the worker never activates and the app silently loses both
// offline support and the update banner that depends on it. Every path here
// must therefore resolve to a real file; serviceWorkerPrecache.test.ts fails if
// one is renamed or removed without this list being updated. The app page
// (/, /index.html) is not stored: navigations are left to the browser (see the
// fetch handler), so a stored copy would never be served.
const STATIC_ASSETS = [
  '/manifest.json',
  '/icons/favicon.ico',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-192-maskable.png',
  '/icons/icon-512-maskable.png',
];

// Install event - cache static assets
//
// Deliberately does NOT call skipWaiting() here. A new build must WAIT instead
// of hijacking pages that are already running the previous bundle: activating
// immediately would let the service worker serve new, content-hashed assets to
// a page still executing old code (a version-skew hazard) with no reload. The
// page posts SKIP_WAITING (see the message handler below) just before it
// reloads onto a new build, which the React app does only when no game is in
// progress or on a Reload tap. On a
// first-ever install there is no active worker to replace, so the browser
// activates this one right away regardless.
function reportLoadError(error) {
  const message = error instanceof Error ? error.message : String(error);
  return self.clients.matchAll({ includeUncontrolled: true }).then((clients) => {
    for (const client of clients) {
      client.postMessage({ type: 'SW_LOAD_ERROR', message });
    }
  });
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      console.log('[SW] Caching static assets');
      return cache.addAll(STATIC_ASSETS);
    }).catch((error) => reportLoadError(error).then(() => {
      throw error;
    }))
  );
});

// Activate event - clean up old caches
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames
          .filter((name) => name !== CACHE_NAME)
          .map((name) => {
            console.log('[SW] Deleting old cache:', name);
            return caches.delete(name);
          })
      ).then(() => self.clients.claim());
    })
  );
});

// Fetch event. Hashed /assets/ files, and packaged images whose URL carries a
// content hash (?v=), are cache-first. Everything else that this worker handles
// is network-first, with the cache as the offline fallback. The live board
// snapshot (/screen.jpg) is not in the cache-first set: its name does not
// change when the panel does.
//
// Navigations are not handled. Serving a stored app page when the network
// failed hid every reason the board was unreachable: a certificate the browser
// no longer trusted produced no warning, only an app whose /api and /events
// requests all failed, and a hard reload changed nothing. The browser now shows
// its own certificate warning or connection error.
self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  if (request.method !== 'GET' || request.mode === 'navigate') {
    return;
  }

  // Skip SSE and API requests - these should always go to network
  if (url.pathname.startsWith('/events') || url.pathname.startsWith('/api/')) {
    return;
  }

  // Skip external requests
  if (url.origin !== location.origin) {
    return;
  }

  // Hashed build output, and packaged images addressed by a content hash.
  // The URL changes when the file does, so a stored copy is the right bytes
  // until the shell points at a new name. Network-first would re-download the
  // file on every load even after the HTTP cache said it was immutable,
  // because this worker handles the request. /logo is an exact path so a
  // longer path is not pulled in with it.
  if (
    url.pathname.startsWith('/assets/') ||
    url.pathname.startsWith('/icons/') ||
    url.pathname.startsWith('/images/') ||
    url.pathname === '/logo'
  ) {
    event.respondWith(cacheFirstHashedAsset(request));
    return;
  }

  event.respondWith(
    // Network first strategy
    fetch(request)
      .then((response) => {
        // Clone the response before caching
        const responseClone = response.clone();

        // Cache successful responses for static assets
        if (response.ok && shouldCache(url.pathname)) {
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(request, responseClone);
          });
        }

        return response;
      })
      .catch(() => {
        // Network failed, try cache
        return caches.match(request).then((cachedResponse) => {
          if (cachedResponse) {
            return cachedResponse;
          }

          // Return a simple offline response for other requests
          return new Response('Offline', {
            status: 503,
            statusText: 'Service Unavailable',
          });
        });
      })
  );
});

// A hashed /assets/ file. Serve the stored copy; fetch and store only on a miss.
function cacheFirstHashedAsset(request) {
  return caches.match(request).then((cached) => {
    if (cached) {
      return cached;
    }
    return fetch(request).then((response) => {
      if (response.ok) {
        const copy = response.clone();
        caches.open(CACHE_NAME).then((cache) => {
          cache.put(request, copy);
        });
      }
      return response;
    });
  });
}

// Determine if a request should be cached
function shouldCache(pathname) {
  // Cache static assets
  if (
    pathname.startsWith('/assets/') ||
    pathname.startsWith('/icons/') ||
    pathname.endsWith('.js') ||
    pathname.endsWith('.css') ||
    pathname.endsWith('.woff') ||
    pathname.endsWith('.woff2') ||
    pathname.endsWith('.png') ||
    pathname.endsWith('.svg') ||
    pathname === '/manifest.json'
  ) {
    return true;
  }
  return false;
}

// Listen for messages from the client
self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    // waitUntil keeps this worker alive until skipWaiting settles. Without it
    // the browser can terminate the worker before it becomes active, so the
    // page's SKIP_WAITING message is lost and Reload appears to do nothing.
    event.waitUntil(self.skipWaiting());
  }
});

