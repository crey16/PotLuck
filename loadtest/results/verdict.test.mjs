// node --test loadtest/results/verdict.test.mjs
//
// measure.sh's per-scenario verdict: is this run valid, given k6's exit
// status, the summary and the k6 log?
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { verdict } from "./verdict.mjs";

const CLEAN_SUMMARY = { metrics: { loadtest_invalid_responses: { count: 0, rate: 0 } } };
const LOG = "running...\nc10 ✓ [ 100% ] 10 VUs 180s\n";

test("exit 0, clean summary and log: ok in both modes", () => {
  for (const mode of ["dry", "measured"]) {
    assert.deepEqual(verdict({ mode, status: 0, summary: CLEAN_SUMMARY, log: LOG }), { ok: true, reasons: [] });
  }
});

test("exit 99 is expected past the knee in a measured run, a failure in a dry run", () => {
  assert.equal(verdict({ mode: "measured", status: 99, summary: CLEAN_SUMMARY, log: LOG }).ok, true);
  const dry = verdict({ mode: "dry", status: 99, summary: CLEAN_SUMMARY, log: LOG });
  assert.equal(dry.ok, false);
  assert.match(dry.reasons.join(" "), /dry run/);
});

test("any other non-zero exit fails", () => {
  for (const status of [1, 107, 255]) {
    assert.equal(verdict({ mode: "measured", status, summary: CLEAN_SUMMARY, log: LOG }).ok, false, String(status));
  }
});

test("401s or 409s counted in the summary invalidate even an exit-99 measured run", () => {
  const summary = { metrics: { loadtest_invalid_responses: { count: 3, rate: 0.1 } } };
  const v = verdict({ mode: "measured", status: 99, summary, log: LOG });
  assert.equal(v.ok, false);
  assert.match(v.reasons.join(" "), /3 invalid/);
});

test("the k6 log's 401 / 409 messages invalidate the run even if the counter is absent", () => {
  for (const line of [
    'level=error msg="[loadtest auth] 401 mid-run: token expired or revoked; results are invalid"',
    'level=error msg="[loadtest play] 409 on h-0012 at f.c: the fixture no longer matches"',
  ]) {
    const v = verdict({ mode: "measured", status: 99, summary: { metrics: {} }, log: LOG + line + "\n" });
    assert.equal(v.ok, false, line);
    assert.match(v.reasons.join(" "), /k6\.log/);
  }
});

test("a missing summary fails", () => {
  const v = verdict({ mode: "measured", status: 0, summary: null, log: LOG });
  assert.equal(v.ok, false);
  assert.match(v.reasons.join(" "), /summary/);
});

test("CLI: reads <dir>/summary.json and k6.log, exits 1 with reasons on failure", () => {
  const dir = mkdtempSync(join(tmpdir(), "verdict-test-"));
  writeFileSync(join(dir, "summary.json"), JSON.stringify(CLEAN_SUMMARY));
  writeFileSync(join(dir, "k6.log"), LOG);
  const script = fileURLToPath(new URL("./verdict.mjs", import.meta.url));
  const ok = spawnSync("node", [script, dir, "measured", "99"], { encoding: "utf8" });
  assert.equal(ok.status, 0, ok.stderr);
  const bad = spawnSync("node", [script, dir, "dry", "99"], { encoding: "utf8" });
  assert.equal(bad.status, 1);
  assert.match(bad.stderr, /dry run/);
});
