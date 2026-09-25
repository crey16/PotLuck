/*
 * PotLuck service worker — M8.10. App shell ONLY.
 *
 * What it caches: the offline page, the manifest and the launcher icon —
 * `SHELL` below, and nothing else, ever. It exists so an installed app opened
 * with no connection shows a page that says so, instead of the browser's
 * dinosaur. It is NOT an offline mode: drills, lessons, ranges and play all
 * come from the server, and the page says that too.
 *
 * What it must never cache, and why:
 *  - /solves/**   the solve pack. Fingerprinted and `immutable` already, so
 *                 the HTTP cache handles it; a second copy here would survive
 *                 a republish (the fingerprint moves, the SW copy would not)
 *                 and could serve solver output against a newer grader.
 *  - /api/**      FastAPI. Every write, every graded answer.
 *  - /_next/**    hashed chunks. Caching them here makes "update" mean two
 *                 things — the SW version and the chunk set — and the two
 *                 can disagree after a deploy.
 *  - cross-origin Supabase auth and data.
 * `isCacheable` is the single decision, and `lib/pwa/sw.test.ts` runs this
 * file and checks it.
 *
 * Versioning: bump VERSION whenever SHELL changes. `activate` deletes every
 * cache that is not this version; the page (components/pwa/PwaShell.tsx)
 * shows "update ready" when a new worker is waiting and posts SKIP_WAITING
 * when the player asks for it — never silently mid-hand.
 */
const VERSION = "potluck-shell-v1";
const SHELL = ["/offline", "/manifest.webmanifest", "/icons/icon-192.png"];

function isCacheable(request, origin) {
  if (request.method !== "GET") return false;
  let url;
  try {
    url = new URL(request.url);
  } catch {
    return false;
  }
  if (url.origin !== origin) return false;
  return SHELL.includes(url.pathname);
}

function isNavigation(request) {
  return request.mode === "navigate";
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((cache) => cache.addAll(SHELL)));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") self.skipWaiting();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (isNavigation(request)) {
    // Network first, always. The cache is consulted only when the network
    // is gone — a stale page is worse than a slow one for a graded answer.
    event.respondWith(
      fetch(request).catch(() =>
        caches.open(VERSION).then((cache) => cache.match("/offline")).then((hit) => hit || Response.error())
      )
    );
    return;
  }
  if (!isCacheable(request, self.location.origin)) return; // passthrough, untouched
  event.respondWith(
    caches.open(VERSION).then((cache) =>
      cache.match(request).then((hit) => hit || fetch(request).then((res) => {
        if (res.ok) cache.put(request, res.clone());
        return res;
      }))
    )
  );
});

// For the test harness only; browsers ignore it.
self.__potluckSw = { VERSION, SHELL, isCacheable };
