// Invoice 360 service worker (S-16.2). It caches the app shell only: built scripts and styles,
// the icons, the manifest and the offline page. Pages, RSC payloads and everything under /api/
// are never intercepted, so no invoice data ever lands in a cache.
//
// Shell files go network first, falling back to the cache: the dev server's chunk names aren't
// content-hashed, so cache first would serve stale code.

const VERSION = "v1";
const CACHE = `invoice360-shell-${VERSION}`;
const OFFLINE = "/offline.html";
const PRECACHE = [
  OFFLINE,
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/apple-touch-icon.png",
];

/** True for the same-origin shell files this worker may cache. */
function isShell(url) {
  if (url.origin !== self.location.origin) return false;
  return (
    url.pathname.startsWith("/_next/static/") ||
    url.pathname.startsWith("/icons/") ||
    PRECACHE.includes(url.pathname)
  );
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(PRECACHE))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith("invoice360-") && key !== CACHE)
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const response = await fetch(request);
    if (response.ok && response.type === "basic") await cache.put(request, response.clone());
    return response;
  } catch (error) {
    const cached = await cache.match(request);
    if (cached) return cached;
    throw error;
  }
}

async function navigate(request) {
  try {
    // Not cached: a page carries the user's data.
    return await fetch(request);
  } catch {
    const offline = await caches.match(OFFLINE);
    return offline ?? Response.error();
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  if (request.mode === "navigate") {
    event.respondWith(navigate(request));
    return;
  }
  if (isShell(new URL(request.url))) event.respondWith(networkFirst(request));
  // Anything else goes to the network as if there were no service worker.
});
