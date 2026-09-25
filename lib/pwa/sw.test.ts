import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import vm from "node:vm";

/**
 * Runs public/sw.js in a bare sandbox and checks the one decision that
 * matters: what it is willing to cache. The rule this pins is in CLAUDE.md
 * and the M8.10 brief — the solve pack must never enter the offline cache,
 * and neither may anything the API or the auth flow serves.
 */
function loadWorker() {
  const src = readFileSync(join(process.cwd(), "public", "sw.js"), "utf8");
  const listeners: Record<string, unknown[]> = {};
  const self: Record<string, unknown> = {
    location: { origin: "https://potluck-poker.vercel.app" },
    addEventListener: (name: string, fn: unknown) => {
      (listeners[name] ??= []).push(fn);
    },
    clients: { claim: () => Promise.resolve() },
    skipWaiting: () => undefined,
  };
  const ctx = vm.createContext({ self, caches: {}, fetch: () => Promise.reject(), Response: { error: () => null }, URL });
  vm.runInContext(src, ctx);
  return { sw: self.__potluckSw as { VERSION: string; SHELL: string[]; isCacheable: (r: unknown, o: string) => boolean }, listeners };
}

const ORIGIN = "https://potluck-poker.vercel.app";
const get = (url: string, method = "GET") => ({ url, method, mode: "no-cors" });

test("the worker registers the four lifecycle listeners", () => {
  const { listeners } = loadWorker();
  for (const name of ["install", "activate", "fetch", "message"]) {
    assert.ok(listeners[name]?.length, `missing ${name} listener`);
  }
});

test("only the shell is cacheable", () => {
  const { sw } = loadWorker();
  for (const path of sw.SHELL) assert.equal(sw.isCacheable(get(ORIGIN + path), ORIGIN), true, path);
  assert.equal(sw.isCacheable(get(`${ORIGIN}/`), ORIGIN), false, "the dashboard is not shell");
});

test("the solve pack, the API, hashed chunks and cross-origin are never cached", () => {
  const { sw } = loadWorker();
  const forbidden = [
    `${ORIGIN}/solves/srp-btn-bb/0123456789abcdef/manifest.json`,
    `${ORIGIN}/solves/srp-btn-bb/0123456789abcdef/flops/AhKd2c.json`,
    `${ORIGIN}/api/play/pack`,
    `${ORIGIN}/api/progress/attempts`,
    `${ORIGIN}/_next/static/chunks/main.js`,
    `${ORIGIN}/auth/callback`,
    "https://ajaryvyorhwnhinzubqd.supabase.co/rest/v1/profiles",
    "https://ajaryvyorhwnhinzubqd.supabase.co/auth/v1/token",
  ];
  for (const url of forbidden) assert.equal(sw.isCacheable(get(url), ORIGIN), false, url);
});

test("a non-GET to a shell path is not cacheable either", () => {
  const { sw } = loadWorker();
  assert.equal(sw.isCacheable(get(`${ORIGIN}/offline`, "POST"), ORIGIN), false);
});

test("the shell list never names the solve pack or the API", () => {
  const { sw } = loadWorker();
  for (const path of sw.SHELL) {
    assert.ok(!path.startsWith("/solves"), path);
    assert.ok(!path.startsWith("/api"), path);
    assert.ok(!path.startsWith("/_next"), path);
  }
});
