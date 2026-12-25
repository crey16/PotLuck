// node --test loadtest/results/meta.test.mjs
//
// summary.meta.json is what report.mjs and prom-export.mjs read back. It used
// to be built by an inline `node -e` block in run.sh; it now lives in meta.mjs
// so what a run records (including which play fixture it used, #45) is tested.
import { test } from "node:test";
import assert from "node:assert/strict";
import { buildMeta } from "./meta.mjs";

const BASE = {
  SCENARIO: "play", STARTED: "2026-12-25T10:00:00Z", ENDED: "2026-12-25T10:11:00Z",
  EXIT_STATUS: "0", GIT_SHA: "abc1234", BASE_URL: "http://localhost:8813",
};

test("defaults match lib/config.js when no knob is set", () => {
  const meta = buildMeta(BASE);
  assert.equal(meta.scenario, "play");
  assert.equal(meta.label, null);
  assert.equal(meta.profile, "vus");
  assert.deepEqual(meta.levels, [5, 10, 20, 40]);
  assert.equal(meta.step_s, 60);
  assert.equal(meta.gap_s, 5);
  assert.equal(meta.think_s, 1);
  assert.equal(meta.p95_ms, 500);
  assert.equal(meta.p99_ms, 0);
  assert.equal(meta.error_rate, 0.01);
  assert.equal(meta.k6_exit_status, 0);
  assert.equal(meta.git_sha, "abc1234");
  assert.equal(meta.started_at, BASE.STARTED);
  assert.equal(meta.ended_at, BASE.ENDED);
  assert.equal(meta.command, "BASE_URL=http://localhost:8813 loadtest/run.sh play");
});

test("play_fixture records PLAY_FIXTURE, or null when the scenario default was used", () => {
  assert.equal(buildMeta(BASE).play_fixture, null);
  const meta = buildMeta({ ...BASE, PLAY_FIXTURE: "../fixtures/play-hands-25.json" });
  assert.equal(meta.play_fixture, "../fixtures/play-hands-25.json");
  assert.match(meta.command, /PLAY_FIXTURE=\.\.\/fixtures\/play-hands-25\.json loadtest\/run\.sh play$/);
});

test("health with HEALTH_DB=1 is recorded as health+db; knobs are numbers", () => {
  const meta = buildMeta({ ...BASE, SCENARIO: "health", HEALTH_DB: "1", LEVELS: "10,25", STEP_S: "180", GAP_S: "30" });
  assert.equal(meta.scenario, "health+db");
  assert.deepEqual(meta.levels, [10, 25]);
  assert.equal(meta.step_s, 180);
  assert.equal(meta.gap_s, 30);
});

test("token material never goes into the meta", () => {
  const meta = buildMeta({ ...BASE, TOKEN: "secret-token", TOKENS_FILE: "/x/tokens.json" });
  const text = JSON.stringify(meta);
  assert.doesNotMatch(text, /secret-token|tokens\.json/);
});
