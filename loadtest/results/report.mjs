#!/usr/bin/env node
// Turn k6 --summary-export JSON into a markdown results table and an SVG plot
// of p50/p95/p99 latency against concurrency level.
//
//   node loadtest/results/report.mjs <summary.json> [more.json ...] [--out <dir>] [--title "..."]
//
// No dependencies (Node ≥18). Reads the per-level submetrics the scenarios
// create via lib/config.js thresholds — `http_req_duration{scenario:c20}` and
// `http_req_duration{scenario:c20,ep:<primary>}` — so one run yields one row
// per concurrency level.
//
// If `<summary>.meta.json` exists next to a summary (written by
// loadtest/run.sh), its step length, profile, target and timestamps are used
// for RPS and for the Prometheus queries in the report. Without it, RPS is
// left blank rather than computed from k6's whole-test rate, which would be
// wrong for every step.
//
// summary-export quirk: a threshold's boolean is `true` when it was BREACHED.

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  levelWindows,
  maxByLevel,
  replicasByLevel,
  rssSamplesFromPrometheus,
  samplesFromHpaTsv,
  samplesFromPrometheus,
} from "./windows.mjs";

const STEP_RE = /^(http_req_duration|http_req_failed|http_reqs|iterations)\{scenario:c(\d+)(?:,ep:([a-z_]+))?\}$/;

export function parseSummary(path) {
  const summary = JSON.parse(readFileSync(path, "utf8"));
  const metaPath = path.replace(/\.json$/, ".meta.json");
  const meta = existsSync(metaPath) ? JSON.parse(readFileSync(metaPath, "utf8")) : {};
  const levels = new Map();
  let primary = null;
  for (const [name, value] of Object.entries(summary.metrics || {})) {
    const match = STEP_RE.exec(name);
    if (!match) continue;
    const [, metric, rawLevel, ep] = match;
    const level = Number(rawLevel);
    if (!levels.has(level)) levels.set(level, { level, all: {}, primary: {} });
    const bucket = ep ? levels.get(level).primary : levels.get(level).all;
    if (ep) primary = ep;
    bucket[metric] = value;
  }
  if (levels.size === 0) {
    throw new Error(
      `${path} has no per-level submetrics. Was it produced by a loadtest/scenarios/*.js ` +
        "run with --summary-export? (k6 only exports submetrics that a threshold names.)",
    );
  }
  const rows = [...levels.values()].sort((a, b) => a.level - b.level);
  const replicas = loadReplicas(dirname(path), meta);
  const rss = loadRss(dirname(path), meta);
  return { path, meta, primary, rows, replicas, rss, checks: summary.metrics.checks, failed: summary.metrics.http_req_failed };
}

// HPA scaling per level, when hpa-log.sh's hpa.tsv (5s resolution, preferred)
// or prom-export.mjs's prometheus.json (15s) sits next to the summary. Needs
// the meta file for the level windows. null = no column.
function loadReplicas(dir, meta) {
  if (!meta.started_at || !meta.levels) return null;
  const windows = levelWindows(meta);
  const tsv = join(dir, "hpa.tsv");
  if (existsSync(tsv)) {
    return { source: "hpa.tsv", byLevel: replicasByLevel(windows, samplesFromHpaTsv(readFileSync(tsv, "utf8"))) };
  }
  const prom = join(dir, "prometheus.json");
  if (existsSync(prom)) {
    const data = JSON.parse(readFileSync(prom, "utf8"));
    return { source: "prometheus.json", byLevel: replicasByLevel(windows, samplesFromPrometheus(data)) };
  }
  return null;
}

// Max resident memory per pod per level (#45), from prom-export.mjs's
// rss_bytes_by_pod. null = no column (old runs, or no meta for the windows).
function loadRss(dir, meta) {
  if (!meta.started_at || !meta.levels) return null;
  const prom = join(dir, "prometheus.json");
  if (!existsSync(prom)) return null;
  const samples = rssSamplesFromPrometheus(JSON.parse(readFileSync(prom, "utf8")));
  if (!samples) return null;
  return { byLevel: maxByLevel(levelWindows(meta), samples) };
}

function rssCell(run, level) {
  const bytes = run.rss.byLevel.get(level);
  return bytes === null || bytes === undefined ? "—" : (bytes / (1024 * 1024)).toFixed(0);
}

function replicasCell(run, level) {
  const r = run.replicas.byLevel.get(level);
  if (!r) return "—";
  return r.min === r.max ? String(r.min) : `${r.min}→${r.max}`;
}

const ms = (value) => (value === undefined || value === null ? "—" : value < 10 ? value.toFixed(2) : value.toFixed(0));
const pct = (value) => (value === undefined ? "—" : `${(value * 100).toFixed(2)}%`);
const breached = (metric) => Object.values(metric?.thresholds || {}).some(Boolean);

function rowCells(row, which, stepS) {
  const bucket = which === "primary" ? row.primary : row.all;
  const dur = bucket.http_req_duration || {};
  const failed = bucket.http_req_failed;
  const count = dur.count ?? row.all.http_reqs?.count;
  const rps = stepS && count !== undefined ? (count / stepS).toFixed(1) : "—";
  const ok = !breached(dur) && !breached(failed);
  return [
    row.level,
    count ?? "—",
    rps,
    ms(dur.med),
    ms(dur["p(95)"]),
    ms(dur["p(99)"]),
    ms(dur.max),
    pct(failed?.value),
    ok ? "pass" : "**FAIL**",
  ];
}

export function table(run, which) {
  const unit = run.meta.profile === "rate" ? "Arrival rate (it/s)" : "Concurrent VUs";
  const header = [unit, "Requests", "RPS", "p50 ms", "p95 ms", "p99 ms", "max ms", "Error rate", "Thresholds"];
  if (run.replicas) header.push("Replicas (min→max)");
  if (run.rss) header.push("Max RSS/pod (MiB)");
  const lines = [`| ${header.join(" | ")} |`, `|${header.map(() => "---").join("|")}|`];
  for (const row of run.rows) {
    const cells = rowCells(row, which, run.meta.step_s);
    if (run.replicas) cells.push(replicasCell(run, row.level));
    if (run.rss) cells.push(rssCell(run, row.level));
    lines.push(`| ${cells.join(" | ")} |`);
  }
  return lines.join("\n");
}

export function knee(run, which) {
  const first = run.rows.find((row) => {
    const bucket = which === "primary" ? row.primary : row.all;
    return breached(bucket.http_req_duration) || breached(bucket.http_req_failed);
  });
  if (!first) return "No level breached the thresholds: the knee is above the highest level tested.";
  const previous = run.rows[run.rows.indexOf(first) - 1];
  return previous
    ? `Thresholds hold at ${previous.level} and break at ${first.level}: the knee is between them.`
    : `Thresholds already break at the lowest level (${first.level}).`;
}

// ---------------------------------------------------------------------------
// SVG plot: one chart, one y-axis (ms), three series. Static image for the
// committed results, with native <title> tooltips on each point when opened
// in a browser. Colours are the dataviz reference palette's first three
// categorical slots, validated all-pairs on a white surface; every series is
// also direct-labelled at its line end, so identity never rests on colour.

const SERIES = [
  { key: "med", label: "p50", color: "#257de0" },
  { key: "p(95)", label: "p95", color: "#f47230" },
  { key: "p(99)", label: "p99", color: "#00b894" },
];

function niceMax(value) {
  if (!(value > 0)) return 1;
  const exp = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 2.5, 5, 10]) if (step * exp >= value) return step * exp;
  return 10 * exp;
}

function escapeXml(text) {
  return String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

export function svg(run, which, title) {
  const W = 720;
  const H = 400;
  const M = { top: 56, right: 72, bottom: 56, left: 64 };
  const pw = W - M.left - M.right;
  const ph = H - M.top - M.bottom;
  const rows = run.rows;
  const bucketOf = (row) => (which === "primary" ? row.primary : row.all).http_req_duration || {};
  const threshold = Number(run.meta.p95_ms) || null;
  const dataPeak = Math.max(...rows.flatMap((row) => SERIES.map((s) => bucketOf(row)[s.key] || 0)));
  // Scale to the data. Only pull the threshold line into view when it is
  // close enough to matter; otherwise a 500 ms line flattens 10 ms of data.
  const showThreshold = Boolean(threshold) && threshold <= dataPeak * 2;
  const yMax = niceMax(Math.max(dataPeak, showThreshold ? threshold : 0) * 1.1);
  const tick = (v) => (yMax >= 10 ? String(Math.round(v)) : v.toFixed(1));
  // Levels are usually geometric (5, 10, 20, 40): space them evenly and label
  // each, rather than squash the low end on a linear axis.
  const x = (i) => M.left + (rows.length === 1 ? pw / 2 : (i * pw) / (rows.length - 1));
  const y = (v) => M.top + ph - (v / yMax) * ph;
  const ink = "#191919";
  const muted = "#666666";
  const grid = "#e6e6e6";
  const parts = [];
  parts.push(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" ` +
      `font-family="system-ui, -apple-system, Segoe UI, sans-serif" role="img" aria-label="${escapeXml(title)}">`,
    `<rect width="${W}" height="${H}" fill="#ffffff"/>`,
    `<text x="${M.left}" y="24" font-size="15" font-weight="600" fill="${ink}">${escapeXml(title)}</text>`,
  );
  // The caveat travels with the image: a smoke-test plot must say so itself.
  const note = [
    run.meta.label,
    threshold && !showThreshold ? `p95 threshold ${threshold} ms is off this scale` : null,
  ].filter(Boolean).join(" · ");
  if (note) {
    parts.push(`<text x="${M.left + pw}" y="44" font-size="11" fill="${muted}" text-anchor="end">${escapeXml(note)}</text>`);
  }
  // Legend, one row under the title.
  SERIES.forEach((s, i) => {
    const lx = M.left + i * 70;
    parts.push(
      `<line x1="${lx}" y1="40" x2="${lx + 16}" y2="40" stroke="${s.color}" stroke-width="2" stroke-linecap="round"/>`,
      `<text x="${lx + 22}" y="44" font-size="12" fill="${muted}">${s.label}</text>`,
    );
  });
  // Grid + y axis.
  for (let i = 0; i <= 5; i += 1) {
    const v = (yMax * i) / 5;
    parts.push(
      `<line x1="${M.left}" y1="${y(v)}" x2="${M.left + pw}" y2="${y(v)}" stroke="${grid}" stroke-width="1"/>`,
      `<text x="${M.left - 8}" y="${y(v) + 4}" font-size="11" fill="${muted}" text-anchor="end">${tick(v)}</text>`,
    );
  }
  parts.push(
    `<text x="16" y="${M.top + ph / 2}" font-size="12" fill="${muted}" text-anchor="middle" ` +
      `transform="rotate(-90 16 ${M.top + ph / 2})">latency (ms)</text>`,
  );
  // X axis labels.
  const unit = run.meta.profile === "rate" ? "arrival rate (iterations/s)" : "concurrent virtual users";
  rows.forEach((row, i) => {
    parts.push(`<text x="${x(i)}" y="${M.top + ph + 20}" font-size="11" fill="${muted}" text-anchor="middle">${row.level}</text>`);
  });
  parts.push(`<text x="${M.left + pw / 2}" y="${H - 14}" font-size="12" fill="${muted}" text-anchor="middle">${unit}</text>`);
  // p95 threshold reference line.
  if (showThreshold) {
    parts.push(
      `<line x1="${M.left}" y1="${y(threshold)}" x2="${M.left + pw}" y2="${y(threshold)}" stroke="${muted}" stroke-width="1" stroke-dasharray="4 4"/>`,
      `<text x="${M.left + pw}" y="${y(threshold) - 6}" font-size="11" fill="${muted}" text-anchor="end">p95 threshold ${threshold} ms</text>`,
    );
  }
  // Series.
  const endLabels = [];
  for (const s of SERIES) {
    const pts = rows.map((row, i) => [x(i), bucketOf(row)[s.key]]).filter(([, v]) => typeof v === "number");
    if (pts.length === 0) continue;
    const d = pts.map(([px, v], i) => `${i ? "L" : "M"}${px.toFixed(1)},${y(v).toFixed(1)}`).join(" ");
    parts.push(`<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`);
    rows.forEach((row, i) => {
      const v = bucketOf(row)[s.key];
      if (typeof v !== "number") return;
      parts.push(
        `<circle cx="${x(i).toFixed(1)}" cy="${y(v).toFixed(1)}" r="4" fill="${s.color}" stroke="#ffffff" stroke-width="2">` +
          `<title>${s.label} at ${row.level}: ${ms(v)} ms</title></circle>`,
      );
    });
    const [lx, lv] = pts[pts.length - 1];
    endLabels.push({ x: lx + 10, y: y(lv) + 4, text: s.label });
  }
  // Nudge end labels apart, upwards (below is the x axis), so they never collide.
  endLabels.sort((a, b) => b.y - a.y);
  endLabels[0].y = Math.min(endLabels[0].y, M.top + ph - 4);
  for (let i = 1; i < endLabels.length; i += 1) {
    if (endLabels[i - 1].y - endLabels[i].y < 14) endLabels[i].y = endLabels[i - 1].y - 14;
  }
  for (const label of endLabels) {
    parts.push(`<text x="${label.x}" y="${label.y}" font-size="12" fill="${ink}">${label.text}</text>`);
  }
  parts.push("</svg>");
  return `${parts.join("\n")}\n`;
}

// ---------------------------------------------------------------------------

function promql(run) {
  const { started_at: start, ended_at: end } = run.meta;
  const window = start && end ? `Run window: \`${start}\` → \`${end}\` (set Grafana's time range to it).\n\n` : "";
  return (
    "Server-side view of the same window (#10's `/api/metrics`, read with Prometheus/Grafana — #20). " +
    "k6 measures client-side, including network and the Ingress hop; the API histogram measures " +
    "inside the middleware. A gap between them is time spent outside the app.\n\n" +
    window +
    "```promql\n" +
    'histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))\n' +
    'histogram_quantile(0.95, sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))\n' +
    '(sum(rate(potluck_http_requests_total{status_class="5xx"}[1m])) or vector(0)) / sum(rate(potluck_http_requests_total[1m]))\n' +
    "sum by (pod) (potluck_http_requests_in_progress)\n" +
    'sum by (pod) (rate(potluck_http_requests_total{route!="/api/metrics"}[1m]))\n' +
    'kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="api"}\n' +
    'kube_horizontalpodautoscaler_status_desired_replicas{horizontalpodautoscaler="api"}\n' +
    'max by (pod) (process_resident_memory_bytes{job="potluck-api"})\n' +
    "```\n"
  );
}

// RPS is count / step_s. k6's gracefulStop lets in-flight iterations finish
// for up to 10s after a level's duration, and their requests are counted in
// that level, so RPS can over-state by at most 10s of tail spread over the
// step (≤ ~6% at 180s). Said in the report rather than silently "corrected".
const RPS_NOTE =
  "RPS = requests ÷ step length. Requests finishing in k6's 10s `gracefulStop` tail are counted " +
  "in their level, so RPS can over-state by up to 10s of traffic per step.";

/** Render one summary's markdown + SVGs. Returns the paths written. */
export function writeReport(summaryPath, { out, title: titleOverride } = {}) {
  const run = parseSummary(resolve(summaryPath));
  const outDir = resolve(out || dirname(run.path));
  mkdirSync(outDir, { recursive: true });
  const stem = basename(run.path).replace(/\.json$/, "");
  const name = run.meta.scenario || stem;
  const title = titleOverride || `${name}: latency by load level`;
  const files = [];

  const svgAll = `${stem}.latency.svg`;
  writeFileSync(join(outDir, svgAll), svg(run, "all", `${title} (all requests)`));
  files.push(join(outDir, svgAll));
  let primaryBlock = "";
  if (run.primary) {
    const svgPrimary = `${stem}.${run.primary}.latency.svg`;
    writeFileSync(join(outDir, svgPrimary), svg(run, "primary", `${title} (${run.primary})`));
    files.push(join(outDir, svgPrimary));
    primaryBlock =
      `\n### \`${run.primary}\` requests only\n\n${table(run, "primary")}\n\n${knee(run, "primary")}\n\n` +
      `![${run.primary} latency](${svgPrimary})\n`;
  }

  const meta = run.meta;
  const described = [
    meta.label ? `**${meta.label}**` : null,
    meta.base_url ? `target \`${meta.base_url}\`` : null,
    meta.profile ? `profile \`${meta.profile}\`` : null,
    meta.step_s ? `${meta.step_s}s per level` : null,
    meta.think_s !== undefined && meta.profile !== "rate" ? `${meta.think_s}s think time` : null,
    meta.p95_ms ? `p95 < ${meta.p95_ms} ms` : null,
    meta.error_rate !== undefined ? `errors < ${pct(Number(meta.error_rate))}` : null,
    meta.play_fixture ? `fixture \`${meta.play_fixture}\`` : null,
    meta.git_sha ? `commit \`${meta.git_sha}\`` : null,
  ].filter(Boolean);

  const section =
    `## ${name}\n\n` +
    (described.length ? `${described.join(" · ")}\n\n` : "") +
    (meta.command ? `\`\`\`sh\n${meta.command}\n\`\`\`\n\n` : "") +
    `### All requests\n\n${table(run, "all")}\n\n${knee(run, "all")}\n\n![latency](${svgAll})\n` +
    primaryBlock +
    `\n${RPS_NOTE}` +
    (run.replicas
      ? ` Replicas from \`${run.replicas.source}\`: the api HPA's current replica count, lowest→highest ` +
        "sampled inside each level's window (— means no sample in that window)."
      : "") +
    (run.rss
      ? " Max RSS/pod from `prometheus.json`: the largest `process_resident_memory_bytes` of any api pod " +
        "sampled inside each level's window, in MiB (— means no sample in that window)."
      : "") +
    "\n" +
    `\nOverall checks: ${pct(run.checks?.value)} passed; overall error rate ${pct(run.failed?.value)}.\n\n` +
    promql(run);
  const mdPath = join(outDir, `${stem}.md`);
  writeFileSync(mdPath, `# Load test results\n\n${section}`);
  return { md: mdPath, files };
}

function main(argv) {
  const takeFlag = (name) => {
    const index = argv.indexOf(`--${name}`);
    if (index < 0) return undefined;
    const [, value] = argv.splice(index, 2);
    return value;
  };
  const out = takeFlag("out");
  const title = takeFlag("title");
  const inputs = argv.filter((item) => !item.startsWith("--"));
  if (inputs.length === 0) {
    console.error("usage: report.mjs <summary.json> [...] [--out dir] [--title text]");
    process.exit(2);
  }
  for (const input of inputs) console.log(`wrote ${writeReport(input, { out, title }).md}`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2));
}
