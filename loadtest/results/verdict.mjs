#!/usr/bin/env node
// Is one scenario's run VALID? measure.sh asks this after every run.
//
//   node loadtest/results/verdict.mjs <run dir> <dry|measured> <k6 exit status>
//
// Reads <run dir>/summary.json and <run dir>/k6.log. Exits 0 if the run
// stands, 1 (reasons on stderr) if it does not:
//
//   - k6 exit 0 is fine; 99 (a threshold breached) is expected past the knee
//     in a measured run but never in a 1-VU dry run; anything else fails.
//   - Any 401 or 409 mid-run makes the results invalid however k6 exited
//     (plan §5.4): a 401 means tokens expired or were revoked, a 409 means
//     the play fixture no longer matches the server. Both show up as a
//     threshold breach that looks exactly like "past the knee", so they are
//     checked separately: the `loadtest_invalid_responses` counter in the
//     summary (lib/config.js) and, belt and braces, the scenarios' own
//     console messages in k6.log.

import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const INVALID_METRIC = "loadtest_invalid_responses";
const INVALID_LOG = /401 mid-run|\] 409 on /;

/**
 * @param {{ mode: "dry"|"measured", status: number, summary: object|null, log: string }} input
 * @returns {{ ok: boolean, reasons: string[] }}
 */
export function verdict({ mode, status, summary, log }) {
  const reasons = [];
  if (status === 99) {
    if (mode === "dry") reasons.push("k6 exit 99: a threshold was breached in a 1-VU dry run, which is never expected");
  } else if (status !== 0) {
    reasons.push(`k6 exited ${status}`);
  }
  if (!summary) {
    reasons.push("no summary.json: k6 produced no summary");
  } else {
    const invalid = summary.metrics?.[INVALID_METRIC]?.count ?? 0;
    if (invalid > 0) {
      reasons.push(`${invalid} invalid response(s) (401 token / 409 fixture) counted in ${INVALID_METRIC}: results are invalid`);
    }
  }
  const lines = String(log || "").split("\n").filter((line) => INVALID_LOG.test(line));
  if (lines.length) {
    reasons.push(`k6.log has ${lines.length} 401/409 message(s), e.g. ${lines[0].trim().slice(0, 160)}`);
  }
  return { ok: reasons.length === 0, reasons };
}

function main([dir, mode, status]) {
  if (!dir || !["dry", "measured"].includes(mode) || !/^\d+$/.test(status ?? "")) {
    console.error("usage: verdict.mjs <run dir> <dry|measured> <k6 exit status>");
    process.exit(2);
  }
  const read = (name) => (existsSync(join(dir, name)) ? readFileSync(join(dir, name), "utf8") : null);
  const raw = read("summary.json");
  const v = verdict({ mode, status: Number(status), summary: raw ? JSON.parse(raw) : null, log: read("k6.log") ?? "" });
  if (v.ok) {
    console.log(status === "99" ? "valid: threshold breached past the knee (expected)" : "valid");
  } else {
    for (const reason of v.reasons) console.error(`INVALID: ${reason}`);
    process.exit(1);
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2));
}
