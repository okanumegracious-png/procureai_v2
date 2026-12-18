const CACHE_NAME = "procureai-shell-v33-icon-only-utilities";
const APP_SHELL = [
  "/",
  "/manifest.webmanifest",
  "/static/styles.css?v=20261218-icon-only-utilities",
  "/static/d3motion.css?v=20261214-d3motion",
  "/static/dark-mode.css?v=20261216-dark-mode",
  "/static/theme.js?v=20261218-login-logo-fix",
  "/static/legal.css?v=20261218-legal-buttons",
  "/static/app.js?v=20261214-mobile-latency",
  "/static/interactions.js?v=20261214-modal-freeze-fix",
  "/static/auth.js?v=20261218-legal-buttons",
  "/static/first-procurement.js?v=20261218-onboarding",
  "/static/first-procurement.css?v=20261218-onboarding",
  "/static/unslop.css?v=20261218-unslop",
  "/static/job-completion.js",
  "/static/procureai-logo-light.png",
  "/static/procureai-logo-dark.png",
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
    // Cache each navigated URL independently. Returning "/" for every
    // navigation caused legal pages and other routes to show the homepage.
    const cachePromise = caches.open(CACHE_NAME);
    const networkPromise = fetch(request).then(response => {
      if (!response.ok) return response;
      return cachePromise.then(cache => cache.put(request, response.clone())).then(() => response);
    });
    event.respondWith(
      cachePromise.then(cache => cache.match(request))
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
