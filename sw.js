/* eslint-disable no-restricted-globals */

const CACHE_PREFIX = "gold-quant-";
const CACHE_VERSION = "v20-owner-20261209";
const STATIC_CACHE = `${CACHE_PREFIX}static-${CACHE_VERSION}`;

const INDEX_URL = new URL("./index.html", self.registration.scope).href;
const NETWORK_ONLY_PREFIXES = ["/api", "/gateway"];
const ACCOUNT_TRADING_PATH =
  /(?:^|[\/._-])(?:account|accounts|balance|balances|position|positions|portfolio|portfolios|order|orders|trade|trades|trading|transaction|transactions|execution|executions|history|market|markets|quote|quotes|price|prices|signal|signals|strategy|strategies|risk|equity|wallet|wallets|broker|brokers|auth|login|logout|session|user|users)(?=$|[\/._-])/i;

const STATIC_DESTINATIONS = {
  script: /\.(?:js|mjs)$/i,
  style: /\.css$/i,
  image: /\.(?:png|jpe?g|svg|webp|ico)$/i,
  manifest: /\.webmanifest$/i,
};

function isNetworkOnlyPath(pathname) {
  return NETWORK_ONLY_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function hasFingerprint(pathname) {
  // Recognize a build hash as a filename token of at least eight characters
  // containing digits or uppercase letters (e.g. app-DlK7b6PQ.js).
  return /(?:^|[._-])(?=[A-Za-z0-9_-]{8,}(?:[._-]|$))(?=[A-Za-z0-9_-]*[0-9]|[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{8,}(?=[._-]|$)/.test(
    pathname.slice(pathname.lastIndexOf("/") + 1),
  );
}

function isHashedStaticAsset(url, request) {
  const extensionPattern = STATIC_DESTINATIONS[request.destination];
  return (
    Boolean(extensionPattern) &&
    extensionPattern.test(url.pathname) &&
    hasFingerprint(url.pathname) &&
    !ACCOUNT_TRADING_PATH.test(url.pathname)
  );
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      try {
        const cache = await caches.open(STATIC_CACHE);
        // The app shell is the sole unhashed exception, used only for offline
        // navigation fallback. It is never used for API or data requests.
        await cache.add(INDEX_URL).catch(() => {});
      } catch {
        // Activation can still proceed; offline fallback is simply unavailable.
      }
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter(
            (key) =>
              key.startsWith(CACHE_PREFIX) && key !== STATIC_CACHE,
          )
          .map((key) => caches.delete(key)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // API/gateway routes and other non-navigation, non-static requests pass
  // through directly. No data request gets a cache lookup or offline fallback.
  if (isNetworkOnlyPath(url.pathname)) return;

  if (request.mode === "navigate") {
    event.respondWith(
      (async () => {
        try {
          return await fetch(request);
        } catch {
          const cache = await caches.open(STATIC_CACHE);
          const index = await cache.match(
            new URL(INDEX_URL, self.location.origin).href,
          );
          return (
            index ||
            new Response("Offline", {
              status: 503,
              headers: { "Content-Type": "text/plain; charset=utf-8" },
            })
          );
        }
      })(),
    );
    return;
  }

  if (!isHashedStaticAsset(url, request)) return;

  event.respondWith(
    (async () => {
      let cache;
      try {
        cache = await caches.open(STATIC_CACHE);
        const cached = await cache.match(request);
        if (cached) return cached;
      } catch {
        // Continue to the network if the Cache API is unavailable.
      }

      const response = await fetch(request);
      if (cache && response.ok && response.type === "basic") {
        await cache.put(request, response.clone()).catch(() => {});
      }
      return response;
    })(),
  );
});
