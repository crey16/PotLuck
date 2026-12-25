// node --test loadtest/results/report.test.mjs
//
// Pins the arithmetic and wording of report.mjs against a synthetic k6
// --summary-export, so the committed results table can be trusted without
// re-deriving it by hand.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parseSummary, table, knee, svg, writeReport } from "./report.mjs";

const PRIMARY = "drill_answer";

// One level's worth of k6 submetrics. `breach` sets the latency threshold
// boolean, which k6 exports as `true` when the threshold was BREACHED.
function level(n, { med, p95, p99, max, count, errRate, breach = false, errBreach = false }) {
  const dur = {
    avg: med, min: 1, med, max, "p(90)": p95 * 0.9, "p(95)": p95, "p(99)": p99, count,
    thresholds: { "p(95)<500": breach },
  };
  const failed = { passes: 0, fails: count, value: errRate, thresholds: { "rate<0.01": errBreach } };
  return {
    [`http_req_duration{scenario:c${n}}`]: dur,
    [`http_req_failed{scenario:c${n}}`]: failed,
    [`http_reqs{scenario:c${n}}`]: { count, rate: 1, thresholds: { "count>=0": false } },
    [`iterations{scenario:c${n}}`]: { count: count / 2, rate: 1, thresholds: { "count>=0": false } },
    [`http_req_duration{scenario:c${n},ep:${PRIMARY}}`]: { ...dur, med: med * 2, count: count / 2 },
    [`http_req_failed{scenario:c${n},ep:${PRIMARY}}`]: failed,
  };
}

function summary(breaks = {}) {
  return {
    metrics: {
      ...level(10, { med: 12.345, p95: 40.4, p99: 61.6, max: 90, count: 1800, errRate: 0, breach: breaks[10] }),
      ...level(25, { med: 20, p95: 120.6, p99: 200.2, max: 300, count: 4500, errRate: 0.001234, breach: breaks[25] }),
      ...level(50, { med: 300, p95: 900.4, p99: 1500, max: 2400, count: 7200, errRate: 0.05, errBreach: breaks[50] }),
      checks: { passes: 99, fails: 1, value: 0.99 },
      http_req_failed: { value: 0.02 },
    },
  };
}

const META = {
  scenario: "drill", label: "SMOKE TEST label", profile: "vus", levels: [10, 25, 50],
  step_s: 180, gap_s: 30, think_s: 1, p95_ms: 500,
  started_at: "2026-12-25T10:00:00Z", ended_at: "2026-12-25T10:11:00Z",
};

function fixture(sum, meta = META) {
  const dir = mkdtempSync(join(tmpdir(), "report-test-"));
  const path = join(dir, "summary.json");
  writeFileSync(path, JSON.stringify(sum));
  if (meta) writeFileSync(join(dir, "summary.meta.json"), JSON.stringify(meta));
  return { dir, path };
}

const rowOf = (md, lvl) =>
  md.split("\n").find((line) => line.startsWith(`| ${lvl} |`)).replace(/ \|$/, "").split(" | ");

test("p50 is med, p95/p99 are p(95)/p(99), error is value×100 to 2dp, RPS is count/step_s", () => {
  const run = parseSummary(fixture(summary()).path);
  const md = table(run, "all");
  const r10 = rowOf(md, 10);
  // | level | requests | rps | p50 | p95 | p99 | max | err | thresholds |
  assert.equal(r10[1], "1800");
  assert.equal(r10[2], (1800 / 180).toFixed(1));
  assert.equal(r10[3], "12"); // med 12.345 ≥ 10 → integer ms
  assert.equal(r10[4], "40");
  assert.equal(r10[5], "62");
  assert.equal(r10[7], "0.00%");
  const r25 = rowOf(md, 25);
  assert.equal(r25[2], "25.0");
  assert.equal(r25[4], "121");
  assert.equal(r25[7], "0.12%");
  assert.equal(rowOf(md, 50)[7], "5.00%");
  // Primary table reads the ep submetric, not the all-requests one.
  assert.equal(rowOf(table(run, "primary"), 10)[3], "25");
});

test("a threshold boolean of true means breached → FAIL; false → pass", () => {
  const run = parseSummary(fixture(summary({ 25: true })).path);
  const md = table(run, "all");
  assert.match(rowOf(md, 10)[8], /^pass/);
  assert.match(rowOf(md, 25)[8], /\*\*FAIL\*\*/);
  // An error-rate breach alone also fails the row.
  const run2 = parseSummary(fixture(summary({ 50: true })).path);
  assert.match(rowOf(table(run2, "all"), 50)[8], /\*\*FAIL\*\*/);
  assert.match(rowOf(table(run2, "all"), 25)[8], /^pass/);
});

test("knee sentence: all pass, middle breaks, first breaks", () => {
  assert.match(knee(parseSummary(fixture(summary()).path), "all"), /above the highest level tested/);
  assert.equal(
    knee(parseSummary(fixture(summary({ 25: true })).path), "all"),
    "Thresholds hold at 10 and break at 25: the knee is between them.",
  );
  assert.equal(
    knee(parseSummary(fixture(summary({ 10: true })).path), "all"),
    "Thresholds already break at the lowest level (10).",
  );
});

test("without a meta file RPS is a dash, never k6's whole-run rate", () => {
  const run = parseSummary(fixture(summary(), null).path);
  for (const lvl of [10, 25, 50]) assert.equal(rowOf(table(run, "all"), lvl)[2], "—");
});

test("SVG has all three series, every level label and the LABEL note", () => {
  const out = svg(parseSummary(fixture(summary()).path), "all", "drill: test");
  for (const series of ["p50", "p95", "p99"]) assert.ok(out.includes(`>${series}</text>`), series);
  for (const lvl of [10, 25, 50]) assert.ok(out.includes(`>${lvl}</text>`), `level ${lvl}`);
  assert.ok(out.includes("SMOKE TEST label"));
  assert.equal((out.match(/<path /g) || []).length, 3);
});

test("a summary with no c<N> submetrics throws", () => {
  const { path } = fixture({ metrics: { http_req_duration: { med: 1 } } });
  assert.throws(() => parseSummary(path), /no per-level submetrics/);
});

test("writeReport writes md + both SVGs and footnotes the gracefulStop RPS over-count", () => {
  const { dir, path } = fixture(summary({ 25: true }));
  const written = writeReport(path);
  const md = readFileSync(join(dir, "summary.md"), "utf8");
  assert.ok(existsSync(join(dir, "summary.latency.svg")));
  assert.ok(existsSync(join(dir, `summary.${PRIMARY}.latency.svg`)));
  assert.equal(written.md, join(dir, "summary.md"));
  assert.match(md, /gracefulStop/);
  assert.match(md, /the knee is between them/);
});

test("importing the module has no side effects (no argv parsing, no exit)", async () => {
  // Reaching this test at all proves the import did not process.exit(2).
  const mod = await import("./report.mjs");
  assert.equal(typeof mod.writeReport, "function");
});

// ---------------------------------------------------------------------------
// T4: replicas (min→max) per level, from hpa.tsv or prometheus.json.

const T0 = Date.parse(META.started_at) / 1000;
const iso = (t) => new Date(t * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
// Levels: c10 [T0, T0+180], c25 [T0+210, T0+390], c50 [T0+420, T0+600].
const HPA_TSV = [
  "utc_iso\tcurrent_replicas\tdesired_replicas\tcpu_utilization_pct\tready_api_pods",
  `${iso(T0 + 5)}\t1\t1\t20\t1`,
  `${iso(T0 + 100)}\t2\t3\t140\t1`,
  `${iso(T0 + 170)}\t3\t3\t90\t3`,
  `${iso(T0 + 200)}\tNA\tNA\tNA\tNA`, // in the gap, and NA: ignored
  `${iso(T0 + 300)}\t4\t4\t95\t4`,
  `${iso(T0 + 380)}\t4\t4\t99\t4`,
  "",
].join("\n");

test("replicas column: min→max of current_replicas per level window, from hpa.tsv", () => {
  const { dir, path } = fixture(summary());
  writeFileSync(join(dir, "hpa.tsv"), HPA_TSV);
  const run = parseSummary(path);
  const md = table(run, "all");
  assert.match(md.split("\n")[0], /Replicas \(min→max\)/);
  assert.equal(rowOf(md, 10)[9], "1→3");
  assert.equal(rowOf(md, 25)[9], "4");
  assert.equal(rowOf(md, 50)[9].replace(/ \|$/, ""), "—");
  writeReport(path);
  assert.match(readFileSync(join(dir, "summary.md"), "utf8"), /Replicas from `hpa\.tsv`/);
});

test("replicas column falls back to prometheus.json when there is no hpa.tsv", () => {
  const { dir, path } = fixture(summary());
  const prom = {
    series: {
      hpa_current_replicas: { result: [{ metric: {}, values: [[T0 + 15, "1"], [T0 + 150, "2"], [T0 + 450, "4"]] }] },
    },
  };
  writeFileSync(join(dir, "prometheus.json"), JSON.stringify(prom));
  const md = table(parseSummary(path), "all");
  assert.equal(rowOf(md, 10)[9], "1→2");
  assert.equal(rowOf(md, 25)[9], "—");
  assert.equal(rowOf(md, 50)[9].replace(/ \|$/, ""), "4");
});

test("no hpa.tsv / prometheus.json (or no meta): no replicas column", () => {
  const md = table(parseSummary(fixture(summary()).path), "all");
  assert.doesNotMatch(md, /Replicas/);
  const { dir, path } = fixture(summary(), null);
  writeFileSync(join(dir, "hpa.tsv"), HPA_TSV);
  assert.doesNotMatch(table(parseSummary(path), "all"), /Replicas/);
});

// ---------------------------------------------------------------------------
// #45: max RSS per pod per level, from prometheus.json's rss_bytes_by_pod.

const MiB = 1024 * 1024;
function rssProm({ withReplicas = false } = {}) {
  const series = {
    rss_bytes_by_pod: {
      result: [
        // pod a: 100 MiB in c10, 150 MiB in c25, a 999 MiB sample in the c10→c25 gap (ignored)
        { metric: { pod: "api-a" }, values: [[T0 + 15, String(100 * MiB)], [T0 + 200, String(999 * MiB)], [T0 + 300, String(150 * MiB)]] },
        // pod b: 120.4 MiB in c10 (the max there), nothing later
        { metric: { pod: "api-b" }, values: [[T0 + 60, String(120.4 * MiB)]] },
      ],
    },
  };
  if (withReplicas) series.hpa_current_replicas = { result: [{ metric: {}, values: [[T0 + 15, "1"]] }] };
  return { series };
}

test("Max RSS/pod column: max over pods and samples inside each level window, in MiB", () => {
  const { dir, path } = fixture(summary());
  writeFileSync(join(dir, "prometheus.json"), JSON.stringify(rssProm()));
  const run = parseSummary(path);
  for (const which of ["all", "primary"]) {
    const md = table(run, which);
    const header = md.split("\n")[0].replace(/^\| | \|$/g, "").split(" | ");
    const col = header.indexOf("Max RSS/pod (MiB)");
    assert.ok(col > 0, `${which} table has the column`);
    assert.equal(rowOf(md, 10)[col].replace(/ \|$/, ""), "120");
    assert.equal(rowOf(md, 25)[col].replace(/ \|$/, ""), "150");
    assert.equal(rowOf(md, 50)[col].replace(/ \|$/, ""), "—");
  }
});

test("Max RSS/pod sits after the replicas column when both are present", () => {
  const { dir, path } = fixture(summary());
  writeFileSync(join(dir, "prometheus.json"), JSON.stringify(rssProm({ withReplicas: true })));
  const header = table(parseSummary(path), "all").split("\n")[0];
  assert.match(header, /Replicas \(min→max\) \| Max RSS\/pod \(MiB\) \|$/);
});

test("no rss_bytes_by_pod series (old runs): no Max RSS column, table unchanged", () => {
  const { dir, path } = fixture(summary());
  const prom = { series: { hpa_current_replicas: { result: [{ metric: {}, values: [[T0 + 15, "1"]] }] } } };
  writeFileSync(join(dir, "prometheus.json"), JSON.stringify(prom));
  const md = table(parseSummary(path), "all");
  assert.doesNotMatch(md, /RSS/);
  assert.match(md.split("\n")[0], /Replicas \(min→max\) \|$/);
});

test("the report's PromQL block lists the RSS query", () => {
  const { dir, path } = fixture(summary());
  writeReport(path);
  assert.ok(
    readFileSync(join(dir, "summary.md"), "utf8").includes('max by (pod) (process_resident_memory_bytes{job="potluck-api"})'),
  );
});

test("the report header names the play fixture when the run recorded one (#45)", () => {
  const { dir, path } = fixture(summary(), { ...META, scenario: "play", play_fixture: "../fixtures/play-hands-25.json" });
  writeReport(path);
  const header = readFileSync(join(dir, "summary.md"), "utf8").split("\n").find((l) => l.startsWith("**SMOKE"));
  assert.match(header, / · fixture `\.\.\/fixtures\/play-hands-25\.json`/);
});

test("no play_fixture in the meta: no fixture in the header", () => {
  const { dir, path } = fixture(summary());
  writeReport(path);
  assert.doesNotMatch(readFileSync(join(dir, "summary.md"), "utf8"), /fixture `/);
});
