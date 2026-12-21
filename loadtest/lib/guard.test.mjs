// node --test loadtest/lib/guard.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { checkTarget, OVERRIDE_ENV, EXTRA_FORBIDDEN_ENV } from "./guard.js";

test("production is refused, and the override does not unlock it", () => {
  for (const url of [
    "https://potluck-poker.vercel.app",
    "https://POTLUCK-POKER.vercel.app/api/health",
    "https://potluck-poker.vercel.app:443",
    "https://potluck-poker.vercel.app.",
    "https://user@potluck-poker.vercel.app",
    "https://hcwk-wizard.vercel.app",
  ]) {
    const result = checkTarget(url, { [OVERRIDE_ENV]: "potluck-poker.vercel.app" });
    assert.equal(result.ok, false, url);
    assert.match(result.reason, /never a load-test target/);
  }
});

test("other vercel.app hosts need the exact-host override", () => {
  const url = "https://potluck-git-feature-crey16.vercel.app";
  assert.equal(checkTarget(url, {}).ok, false);
  assert.equal(checkTarget(url, { [OVERRIDE_ENV]: "1" }).ok, false);
  assert.equal(checkTarget(url, { [OVERRIDE_ENV]: "other.vercel.app" }).ok, false);
  assert.equal(
    checkTarget(url, { [OVERRIDE_ENV]: "potluck-git-feature-crey16.vercel.app" }).ok,
    true,
  );
});

test("local and cluster targets pass", () => {
  for (const url of [
    "http://localhost:8813",
    "http://127.0.0.1:8000",
    "http://api.potluck.svc.cluster.local:8000",
    "https://loadtest.example.dev",
  ]) {
    assert.equal(checkTarget(url, {}).ok, true, url);
  }
});

test("a lookalike that merely contains vercel.app is not treated as vercel", () => {
  assert.equal(checkTarget("https://vercel.app.example.com", {}).ok, true);
  assert.equal(checkTarget("https://notvercel.app", {}).ok, true);
});

test("extra forbidden hosts and non-URLs are refused", () => {
  assert.equal(
    checkTarget("https://poker.example.com", { [EXTRA_FORBIDDEN_ENV]: "a.com, poker.example.com" }).ok,
    false,
  );
  assert.equal(checkTarget("", {}).ok, false);
  assert.equal(checkTarget("localhost:8000", {}).ok, false);
});
