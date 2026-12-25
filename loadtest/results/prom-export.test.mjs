// node --test loadtest/results/prom-export.test.mjs
//
// fetch is injected, so nothing here touches the network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { checkPromUrl, buildQueryUrl, exportRun, replicasSvg, QUERIES } from "./prom-export.mjs";
import { levelWindows } from "./windows.mjs";

const META = {
  scenario: "drill", levels: [10, 25, 50], step_s: 180, gap_s: 30,
  started_at: "2026-12-25T10:00:00Z", ended_at: "2026-12-25T10:11:00Z",
  label: "SMOKE",
};
const T0 = Date.parse(META.started_at) / 1000;

function runDir(meta = META) {
  const dir = mkdtempSync(join(tmpdir(), "prom-export-test-"));
  writeFileSync(join(dir, "summary.meta.json"), JSON.stringify(meta));
  return dir;
}

// A canned Prometheus answer: replicas 1 → 3 → 4 over the run, everything else one flat series.
function fakeFetch(calls) {
  return async (url) => {
    calls.push(url);
    const q = new URL(url).searchParams.get("query");
    const values = q.includes("current_replicas")
      ? [[T0, "1"], [T0 + 200, "3"], [T0 + 420, "4"]]
      : [[T0, "0.01"], [T0 + 15, "0.02"]];
    return {
      ok: true,
      status: 200,
      json: async () => ({ status: "success", data: { resultType: "matrix", result: [{ metric: {}, values }] } }),
    };
  };
}

test("only localhost / 127.0.0.1 Prometheus URLs are accepted", () => {
  for (const ok of ["http://localhost:19090", "http://127.0.0.1:19090/", "http://LOCALHOST:9090"]) {
    assert.doesNotThrow(() => checkPromUrl(ok), ok);
  }
  for (const bad of [
    "http://prometheus.potluck.svc:9090",
    "https://abc.supabase.co",
    "http://localhost.evil.com:19090",
    "http://10.0.0.5:9090",
    "http://user@example.com",
    "file:///etc/passwd",
    "not a url",
  ]) {
    assert.throws(() => checkPromUrl(bad), /refusing/, bad);
  }
});

test("the 5xx ratio is 0, not 'no data', when there were no 5xx responses", () => {
  const q = QUERIES.find((x) => x.name === "ratio_5xx").query;
  assert.match(q, /or vector\(0\)\) \/ sum/);
});

test("memory per pod: rss_bytes_by_pod is the max resident set of each potluck-api pod (#45)", () => {
  const q = QUERIES.find((x) => x.name === "rss_bytes_by_pod");
  assert.ok(q, "QUERIES has rss_bytes_by_pod");
  assert.equal(q.query, 'max by (pod) (process_resident_memory_bytes{job="potluck-api"})');
});

test("query_range URL carries the query, window and 15s step", () => {
  const url = new URL(buildQueryUrl("http://localhost:19090/", "up{job=\"x\"}", 100, 200));
  assert.equal(url.origin + url.pathname, "http://localhost:19090/api/v1/query_range");
  assert.equal(url.searchParams.get("query"), 'up{job="x"}');
  assert.equal(url.searchParams.get("start"), "100");
  assert.equal(url.searchParams.get("end"), "200");
  assert.equal(url.searchParams.get("step"), "15");
});

test("level windows: start_i = started + i·(step+gap), end_i = start_i + step", () => {
  assert.deepEqual(levelWindows(META), [
    { level: 10, start: T0, end: T0 + 180 },
    { level: 25, start: T0 + 210, end: T0 + 390 },
    { level: 50, start: T0 + 420, end: T0 + 600 },
  ]);
});

test("exportRun queries [started−60s, ended+60s], writes prometheus.json and replicas.svg", async () => {
  const dir = runDir();
  const calls = [];
  const data = await exportRun(dir, { promUrl: "http://localhost:19090", fetch: fakeFetch(calls) });
  assert.equal(calls.length, QUERIES.length);
  for (const url of calls) {
    const p = new URL(url).searchParams;
    assert.equal(p.get("start"), String(T0 - 60));
    assert.equal(p.get("end"), String(Date.parse(META.ended_at) / 1000 + 60));
  }
  const saved = JSON.parse(readFileSync(join(dir, "prometheus.json"), "utf8"));
  assert.deepEqual(Object.keys(saved.series).sort(), QUERIES.map((q) => q.name).sort());
  assert.equal(saved.series.hpa_current_replicas.result[0].values.length, 3);
  assert.deepEqual(saved.levels, levelWindows(META));
  assert.deepEqual(data.series, saved.series);
  assert.ok(existsSync(join(dir, "replicas.svg")));
});

test("exportRun refuses a non-local PROM_URL before any fetch", async () => {
  const calls = [];
  await assert.rejects(
    exportRun(runDir(), { promUrl: "http://prometheus:9090", fetch: fakeFetch(calls) }),
    /refusing/,
  );
  assert.equal(calls.length, 0);
});

test("a Prometheus error response fails loudly, naming the query", async () => {
  const fetch = async () => ({ ok: false, status: 400, text: async () => "bad_data", json: async () => ({ status: "error", error: "bad_data" }) });
  await assert.rejects(exportRun(runDir(), { promUrl: "http://localhost:19090", fetch }), /hpa_|p95|5xx|400/);
});

test("replicas.svg draws the current/desired lines and shades every level window", async () => {
  const dir = runDir();
  const data = await exportRun(dir, { promUrl: "http://localhost:19090", fetch: fakeFetch([]) });
  const out = replicasSvg(data);
  assert.equal(out, readFileSync(join(dir, "replicas.svg"), "utf8"));
  for (const lvl of [10, 25, 50]) assert.ok(out.includes(`>${lvl}</text>`), `level ${lvl}`);
  assert.equal((out.match(/class="level"/g) || []).length, 3);
  assert.ok(out.includes(">current</text>"));
  assert.ok(out.includes("SMOKE"));
});
