const CACHE_NAME = "procureai-shell-v21";
const APP_SHELL = [
  "/",
  "/manifest.webmanifest",
  "/static/styles.css?v=20261219-landing",
  "/static/d3motion.css?v=20261214-d3motion",
  "/static/dark-mode.css?v=20261216-dark-mode",
  "/static/theme.js?v=20261216-dark-mode",
  "/static/app.js?v=20261214-mobile-latency",
  "/static/interactions.js?v=20261214-modal-freeze-fix",
  "/static/auth.js?v=20261219-landing",
  "/static/job-completion.js",
  "/static/procureai-icon.svg",
];

self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;

  // Never cache authenticated API responses or user-specific procurement records.
  if (url.pathname.startsWith("/api/")) return;

  if (request.mode === "navigate") {
    // Only the workspace shell is cached here. Public pages such as /welcome
    // and /billing must reach the network or returning visitors would always
    // land back inside the app shell.
    if (url.pathname !== "/") return;
    // Serve the installed shell immediately, then refresh its cached copy.
    const cachePromise = caches.open(CACHE_NAME);
    const networkPromise = fetch(request).then(response => {
      if (!response.ok) return response;
      return cachePromise.then(cache => cache.put("/", response.clone())).then(() => response);
    });
    event.waitUntil(networkPromise.catch(() => {}));
    event.respondWith(
      cachePromise.then(cache => cache.match("/"))
        .then(cached => cached || networkPromise)
        .catch(() => networkPromise)
    );
    return;
  }

  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest") {
    // Shell assets are versioned and pre-cached during install. Cache-first
    // avoids a network round-trip for every asset when opening the Android PWA.
    event.respondWith(
      caches.open(CACHE_NAME).then(async cache => {
        const cached = await cache.match(request);
        if (cached) return cached;
        const response = await fetch(request);
        if (response.ok) await cache.put(request, response.clone());
        return response;
      })
    );
  }
});
