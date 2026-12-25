// Shared k6 configuration: target guard, load profile and thresholds.
//
// Every knob is an environment variable (k6 -e NAME=value or the shell env),
// so a run is fully described by its command line, which the results script
// records next to the numbers.

import { Counter } from "k6/metrics";
import { checkTarget } from "./guard.js";

export function env(name, fallback) {
  const value = __ENV[name];
  return value === undefined || value === "" ? fallback : value;
}

export function envNumber(name, fallback) {
  const raw = env(name, undefined);
  if (raw === undefined) return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value)) {
    throw new Error(`${name}=${JSON.stringify(raw)} is not a number`);
  }
  return value;
}

export function envList(name, fallback) {
  return String(env(name, fallback))
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

// ---------------------------------------------------------------------------
// Target guard — runs in the init context, before any VU starts, so a refused
// target receives zero requests (not even setup()'s).

export const BASE_URL = String(env("BASE_URL", "")).replace(/\/+$/, "");

const verdict = checkTarget(BASE_URL, __ENV);
if (!verdict.ok) {
  // A thrown error in init context makes k6 exit non-zero without running
  // setup() or any VU, and prints this message.
  throw new Error(`[loadtest guard] REFUSING TO RUN. ${verdict.reason}`);
}

// ---------------------------------------------------------------------------
// Load profile.
//
// The knee is found by STEPS: each concurrency level is its own k6 scenario
// (`c<level>`), run back to back. k6 tags every sample with its scenario, and
// the thresholds below create a per-scenario submetric, so one
// --summary-export carries p50/p95/p99 and error rate *per level* — which is
// what results/report.mjs plots. One aggregate number over a ramp would hide
// the knee entirely.
//
// PROFILE=vus  (default) constant-vus per step: LEVELS are concurrent users,
//              each looping one iteration then THINK_S of think time. This is
//              the "X concurrent users" in the issue's headline.
// PROFILE=rate constant-arrival-rate per step: LEVELS are iterations/second,
//              open model — arrivals do not slow down when the server does,
//              so it exposes queueing that a closed VU loop hides.

export const PROFILE = env("PROFILE", "vus");
export const LEVELS = envList("LEVELS", "5,10,20,40").map((item) => {
  const value = Number(item);
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`LEVELS entry ${JSON.stringify(item)} must be a positive integer`);
  }
  return value;
});
export const STEP_S = envNumber("STEP_S", 60);
export const GAP_S = envNumber("GAP_S", 5);
export const THINK_S = envNumber("THINK_S", 1);
export const P95_MS = envNumber("P95_MS", 500);
export const P99_MS = envNumber("P99_MS", 0); // 0 = no p99 threshold
export const ERROR_RATE = envNumber("ERROR_RATE", 0.01);

if (LEVELS.length < 1) throw new Error("LEVELS is empty");
if (!["vus", "rate"].includes(PROFILE)) {
  throw new Error(`PROFILE must be "vus" or "rate", got ${JSON.stringify(PROFILE)}`);
}

export function stepName(level) {
  return `c${level}`;
}

// ---------------------------------------------------------------------------
// Responses that make a run INVALID rather than slow: a 401 mid-run (tokens
// expired or revoked) or a play 409 (fixture no longer matches the server's
// solve branch). They fail their checks and so look exactly like "a threshold
// breached past the knee"; counting them separately, with a count==0
// threshold, puts them in --summary-export where results/verdict.mjs (run by
// measure.sh) refuses the run.

export const invalidResponses = new Counter("loadtest_invalid_responses");

/** Count `status` if it invalidates the run; returns true when it did. */
export function countInvalid(status, what) {
  if (status !== 401 && status !== 409) return false;
  invalidResponses.add(1, { status: String(status), what });
  return true;
}

/** Highest VU count any step can use: the token pool must cover it. */
export function maxVus() {
  const top = Math.max(...LEVELS);
  return PROFILE === "vus" ? top : envNumber("MAX_VUS", top * 4);
}

/** Whole-run duration, for the token-expiry check. */
export function totalDurationS() {
  return LEVELS.length * (STEP_S + GAP_S) + 60;
}

/**
 * Build k6 options for a scenario.
 *
 * @param {object} spec
 * @param {string} spec.exec      exported VU function name
 * @param {string} spec.primary   the `ep` tag of the request the scenario is
 *                                about; it gets its own per-level submetric
 */
export function buildOptions({ exec = "default", primary }) {
  const scenarios = {};
  const thresholds = {
    // Whole-run gates, so a CI dispatch has one pass/fail.
    http_req_failed: [`rate<${ERROR_RATE}`],
    checks: ["rate>0.99"],
    loadtest_invalid_responses: ["count==0"],
  };

  LEVELS.forEach((level, index) => {
    const name = stepName(level);
    const startTime = `${index * (STEP_S + GAP_S)}s`;
    scenarios[name] =
      PROFILE === "vus"
        ? {
            executor: "constant-vus",
            vus: level,
            duration: `${STEP_S}s`,
            startTime,
            gracefulStop: "10s",
            exec,
          }
        : {
            executor: "constant-arrival-rate",
            rate: level,
            timeUnit: "1s",
            duration: `${STEP_S}s`,
            preAllocatedVUs: Math.min(level * 2, maxVus()),
            maxVUs: maxVus(),
            startTime,
            gracefulStop: "10s",
            exec,
          };

    // Thresholds double as "please put this submetric in the summary": k6
    // only exports tagged submetrics that a threshold references. Abort is
    // off on purpose — the run must reach the steps past the knee.
    const latency = [`p(95)<${P95_MS}`];
    if (P99_MS > 0) latency.push(`p(99)<${P99_MS}`);
    thresholds[`http_req_duration{scenario:${name}}`] = latency;
    thresholds[`http_req_failed{scenario:${name}}`] = [`rate<${ERROR_RATE}`];
    thresholds[`http_reqs{scenario:${name}}`] = ["count>=0"];
    thresholds[`iterations{scenario:${name}}`] = ["count>=0"];
    if (primary) {
      thresholds[`http_req_duration{scenario:${name},ep:${primary}}`] = latency;
      thresholds[`http_req_failed{scenario:${name},ep:${primary}}`] = [`rate<${ERROR_RATE}`];
    }
  });

  return {
    scenarios,
    thresholds,
    summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max", "count"],
    // Requests carry Authorization headers; keep them out of any --http-debug
    // paste by default.
    userAgent: "potluck-loadtest/1 (k6)",
  };
}

/** Recorded into the summary so the report can say what was run. */
export function describeRun(scenario) {
  return {
    scenario,
    base_url: BASE_URL,
    profile: PROFILE,
    levels: LEVELS,
    step_s: STEP_S,
    gap_s: GAP_S,
    think_s: THINK_S,
    p95_ms: P95_MS,
    p99_ms: P99_MS,
    error_rate: ERROR_RATE,
  };
}

/**
 * Think time between iterations. Only meaningful in the closed (vus) model:
 * under constant-arrival-rate the executor already paces arrivals, and a
 * sleep would just hold a VU hostage and inflate MAX_VUS.
 */
export function think(sleepFn) {
  if (PROFILE === "vus" && THINK_S > 0) sleepFn(THINK_S);
}
