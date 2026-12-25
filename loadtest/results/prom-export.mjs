#!/usr/bin/env node
// Save the Prometheus side of a run BEFORE the cluster is torn down.
//
//   node loadtest/results/prom-export.mjs <run dir> [--prom http://localhost:19090]
//
// #20's Prometheus keeps its data on an emptyDir, so `k3d cluster delete`
// loses every series. This reads <run dir>/summary.meta.json (written by
// run.sh), runs a query_range (15s step, the scrape interval) over
// [started − 60s, ended + 60s] for each query below, and writes:
//
//   prometheus.json  the raw matrices plus the level windows, for re-plotting
//   replicas.svg     HPA current/desired replicas over time, levels shaded
//
// The queries are the ones report.mjs prints, minus per-pod container CPU:
// #20 scrapes only potluck-api, kube-state-metrics and prometheus — there is
// no cAdvisor job, so container_cpu_usage_seconds_total does not exist. The
// CPU record is the HPA's own utilisation, in hpa-log.sh's hpa.tsv.
//
// Only a Prometheus on localhost / 127.0.0.1 is accepted (the runbook's
// `kubectl port-forward svc/prometheus 19090:9090`). No dependencies, Node ≥18.

import { readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { epoch, levelWindows } from "./windows.mjs";

export const DEFAULT_PROM_URL = "http://localhost:19090";
export const STEP_S = 15;
const PAD_S = 60;

const NOT_METRICS = 'route!="/api/metrics"';
export const QUERIES = [
  { name: "server_p95_s", query: `histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket{${NOT_METRICS}}[1m])))` },
  { name: "server_p95_by_route_s", query: `histogram_quantile(0.95, sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket{${NOT_METRICS}}[1m])))` },
  { name: "ratio_5xx", query: '(sum(rate(potluck_http_requests_total{status_class="5xx"}[1m])) or vector(0)) / sum(rate(potluck_http_requests_total[1m]))' },
  { name: "in_flight_by_pod", query: "sum by (pod) (potluck_http_requests_in_progress)" },
  { name: "rps_by_pod", query: `sum by (pod) (rate(potluck_http_requests_total{${NOT_METRICS}}[1m]))` },
  { name: "hpa_current_replicas", query: 'kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="api"}' },
  { name: "hpa_desired_replicas", query: 'kube_horizontalpodautoscaler_status_desired_replicas{horizontalpodautoscaler="api"}' },
  // Memory per pod (#45): ProcessCollector's RSS, one series per api pod.
  { name: "rss_bytes_by_pod", query: 'max by (pod) (process_resident_memory_bytes{job="potluck-api"})' },
];

/** Throws unless url is http(s) on localhost / 127.0.0.1 with no credentials. */
export function checkPromUrl(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    throw new Error(`refusing: PROM_URL ${JSON.stringify(url)} is not a URL`);
  }
  const host = parsed.hostname.toLowerCase();
  if (!["http:", "https:"].includes(parsed.protocol) || !["localhost", "127.0.0.1"].includes(host) || parsed.username) {
    throw new Error(
      `refusing: PROM_URL must be a port-forwarded Prometheus on localhost or 127.0.0.1, got ${JSON.stringify(url)}`,
    );
  }
  return parsed;
}

export function buildQueryUrl(base, query, start, end, step = STEP_S) {
  const url = new URL("api/v1/query_range", base.endsWith("/") ? base : `${base}/`);
  url.searchParams.set("query", query);
  url.searchParams.set("start", String(start));
  url.searchParams.set("end", String(end));
  url.searchParams.set("step", String(step));
  return url.toString();
}

async function queryRange(fetchFn, base, { name, query }, start, end) {
  const res = await fetchFn(buildQueryUrl(base, query, start, end));
  if (!res.ok) {
    const body = typeof res.text === "function" ? await res.text() : "";
    throw new Error(`Prometheus query ${name} failed: HTTP ${res.status} ${body}`.trim());
  }
  const body = await res.json();
  if (body.status !== "success") throw new Error(`Prometheus query ${name} failed: ${body.error || body.status}`);
  return body.data.result;
}

/** Run every query for the run in `dir`; write prometheus.json + replicas.svg. */
export async function exportRun(dir, { promUrl = DEFAULT_PROM_URL, fetch: fetchFn = globalThis.fetch } = {}) {
  checkPromUrl(promUrl);
  const runDir = resolve(dir);
  const meta = JSON.parse(readFileSync(join(runDir, "summary.meta.json"), "utf8"));
  const start = epoch(meta.started_at) - PAD_S;
  const end = epoch(meta.ended_at) + PAD_S;
  const series = {};
  for (const q of QUERIES) {
    series[q.name] = { query: q.query, result: await queryRange(fetchFn, promUrl, q, start, end) };
  }
  const data = {
    prom_url: promUrl,
    scenario: meta.scenario ?? null,
    label: meta.label ?? null,
    window: { start, end, step_s: STEP_S, started_at: meta.started_at, ended_at: meta.ended_at },
    levels: levelWindows(meta),
    series,
  };
  writeFileSync(join(runDir, "prometheus.json"), `${JSON.stringify(data, null, 2)}\n`);
  writeFileSync(join(runDir, "replicas.svg"), replicasSvg(data));
  return data;
}

// ---------------------------------------------------------------------------
// replicas.svg: a step chart of HPA current (solid) and desired (dashed)
// replicas, with each k6 level's window shaded and labelled. Same palette and
// conventions as report.mjs's latency plots.

function escapeXml(text) {
  return String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

export function replicasSvg(data) {
  const W = 720;
  const H = 320;
  const M = { top: 56, right: 80, bottom: 48, left: 56 };
  const pw = W - M.left - M.right;
  const ph = H - M.top - M.bottom;
  const { start, end } = data.window;
  const pts = (name) =>
    (data.series[name]?.result || []).flatMap((s) => s.values.map(([t, v]) => [Number(t), Number(v)])).sort((a, b) => a[0] - b[0]);
  const lines = [
    { name: "hpa_current_replicas", label: "current", color: "#257de0", dash: "" },
    { name: "hpa_desired_replicas", label: "desired", color: "#f47230", dash: ' stroke-dasharray="5 4"' },
  ].map((l) => ({ ...l, pts: pts(l.name) }));
  const peak = Math.max(1, ...lines.flatMap((l) => l.pts.map(([, v]) => v)));
  const yMax = Math.ceil(peak) + 1;
  const x = (t) => M.left + ((t - start) / (end - start || 1)) * pw;
  const y = (v) => M.top + ph - (v / yMax) * ph;
  const ink = "#191919";
  const muted = "#666666";
  const grid = "#e6e6e6";
  const title = `${data.scenario || "run"}: api replicas (HPA) over the run`;
  const parts = [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" ` +
      `font-family="system-ui, -apple-system, Segoe UI, sans-serif" role="img" aria-label="${escapeXml(title)}">`,
    `<rect width="${W}" height="${H}" fill="#ffffff"/>`,
    `<text x="${M.left}" y="24" font-size="15" font-weight="600" fill="${ink}">${escapeXml(title)}</text>`,
  ];
  if (data.label) {
    parts.push(`<text x="${M.left + pw}" y="44" font-size="11" fill="${muted}" text-anchor="end">${escapeXml(data.label)}</text>`);
  }
  for (const w of data.levels) {
    const x0 = Math.max(M.left, x(w.start));
    const x1 = Math.min(M.left + pw, x(w.end));
    parts.push(
      `<rect class="level" x="${x0.toFixed(1)}" y="${M.top}" width="${Math.max(0, x1 - x0).toFixed(1)}" height="${ph}" fill="#f2f2f2"/>`,
      `<text x="${((x0 + x1) / 2).toFixed(1)}" y="${M.top + ph + 18}" font-size="11" fill="${muted}" text-anchor="middle">${w.level}</text>`,
    );
  }
  for (let v = 0; v <= yMax; v += 1) {
    parts.push(
      `<line x1="${M.left}" y1="${y(v)}" x2="${M.left + pw}" y2="${y(v)}" stroke="${grid}" stroke-width="1"/>`,
      `<text x="${M.left - 8}" y="${y(v) + 4}" font-size="11" fill="${muted}" text-anchor="end">${v}</text>`,
    );
  }
  parts.push(
    `<text x="16" y="${M.top + ph / 2}" font-size="12" fill="${muted}" text-anchor="middle" transform="rotate(-90 16 ${M.top + ph / 2})">replicas</text>`,
    `<text x="${M.left + pw / 2}" y="${H - 10}" font-size="12" fill="${muted}" text-anchor="middle">k6 level (shaded: concurrent VUs), time →</text>`,
  );
  lines.forEach((l, i) => {
    const lx = M.left + i * 90;
    parts.push(
      `<line x1="${lx}" y1="40" x2="${lx + 16}" y2="40" stroke="${l.color}" stroke-width="2"${l.dash}/>`,
      `<text x="${lx + 22}" y="44" font-size="12" fill="${muted}">${l.label}</text>`,
    );
    if (l.pts.length === 0) return;
    // Step-after: a replica count holds until the next sample.
    let d = `M${x(l.pts[0][0]).toFixed(1)},${y(l.pts[0][1]).toFixed(1)}`;
    for (let k = 1; k < l.pts.length; k += 1) {
      d += ` H${x(l.pts[k][0]).toFixed(1)} V${y(l.pts[k][1]).toFixed(1)}`;
    }
    d += ` H${(M.left + pw).toFixed(1)}`;
    parts.push(`<path d="${d}" fill="none" stroke="${l.color}" stroke-width="2"${l.dash}/>`);
    const last = l.pts[l.pts.length - 1][1];
    parts.push(`<text x="${M.left + pw + 6}" y="${y(last) + 4 + i * 13}" font-size="12" fill="${ink}">${l.label}</text>`);
  });
  parts.push("</svg>");
  return `${parts.join("\n")}\n`;
}

async function main(argv) {
  const i = argv.indexOf("--prom");
  const promUrl = i >= 0 ? argv.splice(i, 2)[1] : process.env.PROM_URL || DEFAULT_PROM_URL;
  const [dir] = argv;
  if (!dir) {
    console.error("usage: prom-export.mjs <run dir> [--prom http://localhost:19090]");
    process.exit(2);
  }
  const data = await exportRun(dir, { promUrl });
  let empty = 0;
  for (const [name, s] of Object.entries(data.series)) {
    const samples = s.result.reduce((n, r) => n + r.values.length, 0);
    if (samples === 0) empty += 1;
    console.log(`${name.padEnd(24)} ${String(s.result.length).padStart(3)} series ${String(samples).padStart(5)} samples`);
  }
  console.log(`wrote ${join(resolve(dir), "prometheus.json")} and replicas.svg`);
  if (empty) console.error(`warning: ${empty} quer${empty === 1 ? "y" : "ies"} returned no samples for this window`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch((err) => {
    console.error(err.message);
    process.exit(1);
  });
}
