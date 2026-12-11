/**
 * MyGarage Service Worker
 * Provides offline capabilities and caching for PWA functionality
 *
 * Cache invalidation: the registering page passes ?v=<app_version> when calling
 * register('/sw.js?v=...'). We read that here so every release gets its own
 * cache buckets, and the `activate` handler deletes stale ones. Without this,
 * a hardcoded cache name silently retains stale shells across deploys, which
 * produces the "white screen on restart" symptom when chunk hashes change.
 */

const SCOPE = new URL('./', self.location.href).pathname; // "/" or "/mygarage/"
const SW_URL = new URL(self.location.href);
const SW_VERSION = SW_URL.searchParams.get('v') || 'dev';
const CACHE_NAME = `mygarage-static-${SW_VERSION}`;
const RUNTIME_CACHE = `mygarage-runtime-${SW_VERSION}`;
const OFFLINE_URL = SCOPE + 'offline.html';
// Inside the scope, the API is SCOPE + 'api/' (an app mounted at /api/ keeps
// its assets under it). Outside it, any /api/ path counts: an app moved between
// / and a sub-path on the same version shares cache names with the old install (#332).
const isApiPath = (pathname) => {
  if (!pathname.startsWith(SCOPE)) return /\/api(\/|$)/.test(pathname);
  const rest = pathname.slice(SCOPE.length);
  return rest === 'api' || rest.startsWith('api/');
};

// Replaced at build time by the mygarage-sw-font-assets Vite plugin.
const FONT_ASSETS = /*__FONT_ASSETS__*/[];

// Precache only immutable shell pieces. Do NOT precache `/` or `/index.html`:
// those are mutable on each deploy and the navigation handler already serves
// them network-first with a cache fallback.
//
// These 4 are the irreducible core of the offline guarantee: cached via a
// single atomic `cache.addAll()` below, so any one of them failing correctly
// fails the whole install — without them there is no offline story anyway.
const STATIC_ASSETS = [
  SCOPE + 'manifest.json',
  SCOPE + 'icon-192.png',
  SCOPE + 'icon-512.png',
  OFFLINE_URL,
];

// Install event - cache static assets
self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const staticCache = await caches.open(CACHE_NAME);
      await staticCache.addAll(STATIC_ASSETS);

      // Fonts are best-effort: cached one at a time so a single failed font
      // fetch (large file, extra proxy hop) can't reject an addAll() and take
      // the core assets above down with it. A missing font just degrades to
      // fallback glyphs.
      await Promise.all(
        FONT_ASSETS.map(async (f) => {
          const url = SCOPE + f.replace(/^\.\//, '');
          try {
            const response = await fetch(url);
            if (response && response.ok) {
              await staticCache.put(url, response.clone());
            }
          } catch (error) {
            console.warn('[PWA] Font precache skipped:', url, error);
          }
        })
      );
    })()
  );
  self.skipWaiting();
});

// Activate event - clean up old caches
self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const cacheNames = await caches.keys();
      await Promise.all(
        cacheNames
          .filter((name) => name !== CACHE_NAME && name !== RUNTIME_CACHE)
          .map((name) => caches.delete(name))
      );
      // Local builds share a version, so this can be the same runtime cache an
      // older worker filed account answers in. Those go; shell and locales stay.
      const runtimeCache = await caches.open(RUNTIME_CACHE);
      const requests = await runtimeCache.keys();
      await Promise.all(
        requests
          .filter((request) => isApiPath(new URL(request.url).pathname))
          .map((request) => runtimeCache.delete(request))
      );
    })()
  );
  self.clients.claim();
});

// Fetch event - serve from cache, fallback to network
self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  // Skip non-GET requests
  if (request.method !== 'GET') {
    return;
  }

  // Hands off anything cross-origin (map tiles, mostly). A fetch() in here is
  // held to connect-src 'self', so re-fetching an OSM tile got it blocked and
  // every map went grey. The browser loads it fine on its own under img-src.
  if (url.origin !== self.location.origin) {
    return;
  }

  // Navigation requests - network with 5s timeout, then offline fallback.
  //
  // We also catch non-navigate *document* requests here (request.destination
  // === 'document'): browser link-prefetch and Cloudflare Speculative Loading
  // fetch SPA routes like /vehicles/{vin} with mode !== 'navigate'. Without this
  // they fell through to the static-asset branch below, whose deliberate
  // `throw lastError` surfaced as an "Uncaught (in promise) Failed to fetch"
  // whenever the speculative fetch was cancelled or hit a transient edge error.
  if (request.mode === 'navigate' || request.destination === 'document') {
    event.respondWith(
      Promise.race([
        fetch(request),
        new Promise((_, reject) =>
          setTimeout(() => reject(new Error('Navigation timeout')), 5000)
        ),
      ]).catch(async () => {
        const cache = await caches.open(CACHE_NAME);
        const offlinePage = await cache.match(OFFLINE_URL);
        return offlinePage || caches.match(SCOPE + 'index.html');
      })
    );
    return;
  }

  // Translation files - network first (same as API) to pick up new versions
  if (url.pathname.startsWith(SCOPE + 'locales/')) {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const responseClone = response.clone();
          caches.open(RUNTIME_CACHE).then((cache) => {
            cache.put(request, responseClone);
          });
          return response;
        })
        .catch(() => {
          return caches.match(request).then((cached) => {
            if (cached) {
              return cached;
            }
            return new Response(
              JSON.stringify({}),
              {
                headers: { 'Content-Type': 'application/json' },
                status: 503,
              }
            );
          });
        })
    );
    return;
  }

  // API requests - network only, never a cached copy (#332). The server answers
  // for whoever owns the browser's cookie, not whoever this tab shows, so a
  // copy kept here could go to the next person on a network blip. Pages that
  // work offline keep their own copies, filed by account.
  if (isApiPath(url.pathname)) {
    event.respondWith(
      fetch(request).catch(
        () =>
          new Response(JSON.stringify({ error: 'Offline - data unavailable' }), {
            headers: { 'Content-Type': 'application/json' },
            status: 503,
          })
      )
    );
    return;
  }

  // Static assets - cache first, network with retry on failure.
  //
  // The retry is important: if a deploy ships new chunk hashes, the cache
  // is empty for those chunks, and a single network request can fail during
  // the backend's 5-10s cold-start window. Without retry, we'd silently
  // return a 503 — the SPA can't mount and the user sees a white screen
  // with no diagnostic. Three attempts with exponential backoff cover a
  // normal restart; after that, we let the real network error surface so
  // the browser shows it in DevTools instead of swallowing it.
  // This matches across every cache, which is fine now: nothing under /api/
  // gets here or is cached anywhere, and activate purges what older workers left.
  event.respondWith(
    caches.match(request).then(async (cached) => {
      if (cached) {
        return cached;
      }

      const delays = [0, 500, 1500];
      let lastError;
      for (const delay of delays) {
        if (delay > 0) {
          await new Promise((resolve) => setTimeout(resolve, delay));
        }
        try {
          const response = await fetch(request);
          if (response && response.status === 200 && response.type === 'basic') {
            const responseClone = response.clone();
            caches.open(RUNTIME_CACHE).then((cache) => {
              cache.put(request, responseClone);
            });
          }
          return response;
        } catch (err) {
          lastError = err;
        }
      }
      throw lastError;
    })
  );
});

// Listen for messages from the app
self.addEventListener('message', (event) => {
  // SECURITY: Validate message origin to prevent XSS and message spoofing (CWE-20291)
  // Only accept messages from same origin (the app itself)
  if (event.origin !== self.location.origin) {
    console.warn('[PWA Security] Rejected postMessage from unauthorized origin:', event.origin);
    return;
  }

  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }

  // The page asks before it trusts this worker to keep no account data. An
  // older worker never answers, so the page treats it as one that does (#332).
  if (event.data && event.data.type === 'MYGARAGE_CAPABILITIES' && event.ports && event.ports[0]) {
    event.ports[0].postMessage({ accountData: false });
  }

  // Proactively cache all translation files for a language
  if (event.data && event.data.type === 'CACHE_LANGUAGE') {
    const lang = event.data.lang;
    if (!lang || lang === 'en') return; // English is bundled inline

    const namespaces = ['common', 'nav', 'settings', 'vehicles', 'forms', 'analytics'];
    const version = event.data.version || '0';

    event.waitUntil(
      caches.open(RUNTIME_CACHE).then((cache) => {
        return Promise.all(
          namespaces.map(async (ns) => {
            const url = SCOPE + `locales/${lang}/${ns}.json?v=${version}`;
            try {
              const response = await fetch(url);
              if (response && response.ok) {
                await cache.put(url, response.clone());
              }
            } catch (err) {
              // Silently skip — file may not exist yet for this namespace
            }
          })
        );
      })
    );
  }
});
