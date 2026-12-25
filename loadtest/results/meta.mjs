#!/usr/bin/env node
// Write summary.meta.json for one run: what was run, where, when, at which
// commit. Called by run.sh after k6 exits:
//
//   SCENARIO=... STARTED=... ENDED=... EXIT_STATUS=... GIT_SHA=... \
//     node loadtest/results/meta.mjs <out>/summary.meta.json
//
// Everything else comes from the same environment k6 read (lib/config.js), so
// the defaults here must match config.js's. Built with node so values are
// JSON-escaped; TOKEN/TOKENS_FILE contents never go in.

import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Knobs echoed into the reproducible `command` line, in this order.
const COMMAND_KEYS = [
  "BASE_URL", "PROFILE", "LEVELS", "STEP_S", "GAP_S", "THINK_S", "P95_MS", "P99_MS", "ERROR_RATE", "HEALTH_DB",
  "PLAY_FIXTURE",
];

export function buildMeta(e) {
  const num = (v, d) => (v === undefined || v === "" ? d : Number(v));
  return {
    scenario: e.SCENARIO + (e.SCENARIO === "health" && e.HEALTH_DB === "1" ? "+db" : ""),
    label: e.LABEL || null,
    base_url: e.BASE_URL,
    profile: e.PROFILE || "vus",
    levels: (e.LEVELS || "5,10,20,40").split(",").map(Number),
    step_s: num(e.STEP_S, 60),
    gap_s: num(e.GAP_S, 5),
    think_s: num(e.THINK_S, 1),
    p95_ms: num(e.P95_MS, 500),
    p99_ms: num(e.P99_MS, 0),
    error_rate: num(e.ERROR_RATE, 0.01),
    // Which hands play.js drew from (#45): null = the scenario's default,
    // the 6-flop warm-cache control (fixtures/play-hands.json).
    play_fixture: e.PLAY_FIXTURE || null,
    started_at: e.STARTED,
    ended_at: e.ENDED,
    k6_exit_status: Number(e.EXIT_STATUS),
    git_sha: e.GIT_SHA,
    command: COMMAND_KEYS.filter((k) => e[k] !== undefined && e[k] !== "")
      .map((k) => `${k}=${e[k]}`)
      .concat([`loadtest/run.sh ${e.SCENARIO}`])
      .join(" "),
  };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [out] = process.argv.slice(2);
  if (!out) {
    console.error("usage: meta.mjs <summary.meta.json>");
    process.exit(2);
  }
  writeFileSync(out, `${JSON.stringify(buildMeta(process.env), null, 2)}\n`);
}
