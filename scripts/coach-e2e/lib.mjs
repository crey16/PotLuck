// Pure helpers for the coach E2E (#62). No I/O here: e2e.mjs does the
// driving, these decide what its observations mean. Tested by lib.test.mjs.
import { randomBytes } from "node:crypto";
import os from "node:os";

/** The only origins the browser may contact during a run. */
export const ALLOWED_ORIGINS = ["http://localhost:3100", "http://127.0.0.1:54321"];

/** The engine's dev port. The browser must never reach it. */
export const ENGINE_PORT = "8090";

/**
 * Mirrors `COACH_RECHECK_MS` in lib/play/coachLive.ts (a test reads that file
 * so the two cannot drift).
 */
export const COACH_RECHECK_MS = 30_000;

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);
const NON_NETWORK = new Set(["data:", "blob:", "about:", "chrome:", "chrome-error:"]);

export function isLoopbackUrl(value) {
  if (typeof value !== "string" || value === "") return false;
  try {
    return LOOPBACK.has(new URL(value).hostname);
  } catch {
    return false;
  }
}

function hostPort(u) {
  const port = u.port || (u.protocol === "https:" || u.protocol === "wss:" ? "443" : "80");
  return `${u.hostname}:${port}`;
}

/**
 * Every browser request's origin must be allowed. ws/wss are compared as
 * http/https. Returns violations `{origin, reason}` (never the full URL, so
 * no token in a query string reaches a report).
 */
export function checkOrigins(urls, { allowed = ALLOWED_ORIGINS, engineUrl } = {}) {
  let engine = null;
  if (engineUrl) {
    try {
      engine = hostPort(new URL(engineUrl));
    } catch {
      engine = null;
    }
  }
  const violations = [];
  for (const raw of urls) {
    let u;
    try {
      u = new URL(raw);
    } catch {
      violations.push({ origin: "(unparseable)", reason: "unparseable" });
      continue;
    }
    if (NON_NETWORK.has(u.protocol)) continue;
    const scheme = u.protocol === "ws:" ? "http:" : u.protocol === "wss:" ? "https:" : u.protocol;
    const origin = `${scheme}//${u.host}`;
    let reason = null;
    if (u.port === ENGINE_PORT || (engine && hostPort(u) === engine)) reason = "engine";
    else if (u.hostname.endsWith(".supabase.co") || u.hostname.endsWith(".supabase.com")) reason = "production supabase";
    else if (!LOOPBACK.has(u.hostname)) reason = "non-loopback";
    else if (!allowed.includes(origin)) reason = "unexpected origin";
    if (reason) violations.push({ origin: `${u.protocol}//${u.host}`, reason });
  }
  return violations;
}

/** The tag the UI must show: mirrors `explanationLabel` in lib/play/coach.ts. */
export function expectedLabel({ source, ai }) {
  return ai || source !== "template" ? "AI-written" : "Summary";
}

/**
 * Does what the page showed match the response? `hasFootnote` is the review
 * footnote ("Written by an AI model…"): required exactly when AI-written.
 * Pass null for the live note, which has none.
 */
export function labelMatches(response, shownTag, hasFootnote) {
  const want = expectedLabel(response);
  if (String(shownTag ?? "").trim() !== want) return false;
  if (hasFootnote === null || hasFootnote === undefined) return true;
  return hasFootnote === (want === "AI-written");
}

/**
 * Count the coach's JSON log lines (api/coach/logs.py) in the API's stderr.
 * Lines may carry a `[api] ` prefix from concurrently. Only counts are kept:
 * no ids, no text.
 */
export function parseCoachLog(input) {
  const lines = Array.isArray(input) ? input : String(input ?? "").split("\n");
  const s = {
    explanations: 0,
    bySource: { llm: 0, llm_retry: 0, template: 0 },
    byMode: { live: 0, review: 0 },
    cached: 0,
    groundingFailed: 0,
    unavailable: 0,
    engineStateChanges: 0,
    elapsed: { live: [], review: [] },
  };
  for (const raw of lines) {
    const at = raw.indexOf("{");
    if (at === -1) continue;
    let ev;
    try {
      ev = JSON.parse(raw.slice(at));
    } catch {
      continue;
    }
    if (!ev || typeof ev.logger !== "string" || !ev.logger.startsWith("api.coach")) continue;
    if (ev.msg === "coach explanation") {
      s.explanations += 1;
      if (ev.source in s.bySource) s.bySource[ev.source] += 1;
      if (ev.mode in s.byMode) {
        s.byMode[ev.mode] += 1;
        if (typeof ev.elapsed_s === "number") s.elapsed[ev.mode].push(ev.elapsed_s);
      }
      if (ev.cached === true) s.cached += 1;
    } else if (ev.msg === "coach grounding failed") {
      s.groundingFailed += 1;
    } else if (ev.msg === "coach unavailable") {
      s.unavailable += 1;
    } else if (typeof ev.msg === "string" && ev.msg.startsWith("coach engine:")) {
      s.engineStateChanges += 1;
    }
  }
  return s;
}

/** Whether `secret` occurs in `haystack` (string or Buffer). Boolean only. */
export function containsSecret(haystack, secret) {
  if (typeof secret !== "string" || secret.length < 8) {
    throw new Error("containsSecret: secret must be at least 8 characters");
  }
  if (haystack === null || haystack === undefined) return false;
  if (Buffer.isBuffer(haystack)) return haystack.includes(secret);
  return String(haystack).includes(secret);
}

// Mirrors scripts/coach-eval/report.py's sanitizer (#61).
const RULES = [
  ["email", /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/],
  ["uuid", /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/i],
  ["home path", /\/(?:Users|home)\/[^/\s]+/],
  ["test user", /\bplayer[12]\b/i],
  ["jwt", /\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}/],
];

function localWords() {
  const words = [];
  try {
    words.push(os.userInfo().username);
  } catch {
    // no user is fine
  }
  const host = os.hostname().split(".")[0];
  if (host) words.push(host);
  return words;
}

/**
 * Throw if `text` holds anything that must not be committed; otherwise return
 * it unchanged. `words` defaults to the local user and host names; `extra`
 * adds more (the engine key, the throwaway username). Errors never echo the
 * offending text.
 */
export function sanitize(text, { words = localWords(), extra = [] } = {}) {
  for (const [name, pattern] of RULES) {
    if (pattern.test(text)) throw new Error(`refusing to write: output contains a ${name}`);
  }
  const lowered = text.toLowerCase();
  for (const w of [...words, ...extra]) {
    if (typeof w === "string" && w.length >= 3 && lowered.includes(w.toLowerCase())) {
      throw new Error("refusing to write: output contains a local user or host name, or a secret");
    }
  }
  return text;
}

const SCRUBS = [
  [/\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}/g, "<jwt>"],
  [/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "<email>"],
  [/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "<uuid>"],
  [/\/(?:Users|home)\/[^\s:]+/g, "<home>"],
  [/\bplayer[12]\b/gi, "<shared user>"],
];

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/**
 * Make an error message reportable: replace everything `sanitize` would
 * refuse, plus local words and secrets, and cap it at 300 characters.
 */
export function scrub(text, { words = localWords(), extra = [] } = {}) {
  let out = String(text ?? "");
  for (const [pattern, repl] of SCRUBS) out = out.replace(pattern, repl);
  for (const w of [...words, ...extra]) {
    if (typeof w === "string" && w.length >= 3) out = out.replace(new RegExp(escapeRe(w), "gi"), "<redacted>");
  }
  return out.length > 300 ? `${out.slice(0, 297)}...` : out;
}

/** Should a hand dealt at `dealtAtMs` re-check status after a loss at `lostAtMs`? */
export function expectRecheck(lostAtMs, dealtAtMs) {
  return lostAtMs !== null && lostAtMs !== undefined && dealtAtMs - lostAtMs >= COACH_RECHECK_MS;
}

/**
 * Requests `{start, end}` (end null = never finished) must not overlap.
 * Returns `{index, overlapsWith}` per offender, indexes into the start-sorted list.
 */
export function checkNoOverlap(intervals) {
  const sorted = [...intervals].sort((a, b) => a.start - b.start);
  const out = [];
  let latestEnd = -Infinity;
  let latestIdx = -1;
  sorted.forEach((iv, i) => {
    if (i > 0 && iv.start < latestEnd) out.push({ index: i, overlapsWith: latestIdx });
    const end = iv.end === null || iv.end === undefined ? Infinity : iv.end;
    if (end > latestEnd) {
      latestEnd = end;
      latestIdx = i;
    }
  });
  return out;
}

/**
 * Each live explain must be sent after its decision's POST returned (play is
 * never blocked on the coach, and the coach never runs ahead of the save).
 */
export function liveCallsFollowDecisions(decisions, liveCalls) {
  const byId = new Map(decisions.map((d) => [d.id, d.respondedAt]));
  const early = [];
  const unknown = [];
  const duplicates = [];
  const seen = new Set();
  for (const c of liveCalls) {
    if (!byId.has(c.decisionId)) {
      unknown.push(c.decisionId);
      continue;
    }
    if (seen.has(c.decisionId)) duplicates.push(c.decisionId);
    seen.add(c.decisionId);
    if (c.sentAt < byId.get(c.decisionId)) early.push(c.decisionId);
  }
  return { ok: early.length + unknown.length + duplicates.length === 0, early, unknown, duplicates };
}

/**
 * Do the local `coach_explanations` rows agree with what the browser got?
 * Per mode: at least one row per decision that got an AI answer (those are
 * always stored, barring a DB error), at most one per decision that got any
 * 200 (a template whose retry ran out of time is served but not stored), no
 * row for a decision that only ever got a 503 (an outage is never cached),
 * and every row under the current prompt version.
 * `responses`: `{decisionId, mode, status, source}`; `rows`: `{decisionId, mode, promptVersion}`.
 */
export function cacheRowsConsistent(responses, rows, promptVersion) {
  const problems = [];
  for (const mode of ["live", "review"]) {
    const ok200 = new Set();
    const ai = new Set();
    for (const r of responses) {
      if (r.mode !== mode || r.status !== 200) continue;
      ok200.add(r.decisionId);
      if (r.source === "llm" || r.source === "llm_retry") ai.add(r.decisionId);
    }
    const mine = rows.filter((row) => row.mode === mode);
    const stored = new Set(mine.map((row) => row.decisionId));
    const missing = [...ai].filter((id) => !stored.has(id)).length;
    if (missing) problems.push(`${mode}: ${ai.size - missing} rows for ${ai.size} AI answers`);
    if (mine.some((row) => !ok200.has(row.decisionId))) {
      problems.push(`row for a decision that never got a 200 (${mode})`);
    }
  }
  if (rows.some((row) => row.promptVersion !== promptVersion)) {
    problems.push(`a row has a prompt_version other than ${promptVersion}`);
  }
  return { ok: problems.length === 0, problems };
}

/** A dotenv-style file as an object, in memory. Later lines win. */
export function parseEnv(text) {
  const env = {};
  for (const line of String(text).split("\n")) {
    const m = line.match(/^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$/);
    if (!m) continue;
    let v = m[2].replace(/\r$/, "");
    if ((v.startsWith('"') && v.endsWith('"') && v.length >= 2) || (v.startsWith("'") && v.endsWith("'") && v.length >= 2)) {
      v = v.slice(1, -1);
    }
    env[m[1]] = v;
  }
  return env;
}

/** A throwaway local user. `tag` is random bytes (injectable for tests). */
export function throwawayIdentity(tag = randomBytes(4)) {
  const hex = Buffer.from(tag).toString("hex");
  return {
    username: `coach_e2e_${hex}`,
    email: `coach-e2e-${hex}@potluck.local`,
    password: `e2e-${randomBytes(18).toString("base64url")}`,
  };
}

/** Nearest-rank percentile of a copy of `xs`; null when empty. */
export function percentile(xs, p) {
  if (!xs.length) return null;
  const sorted = [...xs].sort((a, b) => a - b);
  const rank = Math.max(1, Math.ceil((p / 100) * sorted.length));
  return sorted[Math.min(rank, sorted.length) - 1];
}

const cell = (v) => String(v ?? "").replace(/\r?\n/g, " ").replace(/\|/g, "\\|");
const secs = (v) => (v === null || v === undefined ? "-" : `${v.toFixed(2)} s`);

function latencyLine(name, xs) {
  if (!xs || !xs.length) return `- ${name}: no samples`;
  return `- ${name}: n=${xs.length}, p50 ${secs(percentile(xs, 50))}, p95 ${secs(percentile(xs, 95))}, max ${secs(Math.max(...xs))}`;
}

/** The committed report.md. The caller runs it through `sanitize`. */
export function renderReport(r) {
  const checks = r.checks ?? [];
  const failed = checks.filter((c) => !c.pass).length;
  const out = [];
  out.push(`# Coach E2E — ${r.date}`, "");
  out.push(
    failed
      ? `**FAIL**: ${failed} of ${checks.length} checks failed.`
      : `**PASS**: ${checks.length} of ${checks.length} checks passed.`,
    "",
  );
  out.push("Generated by `scripts/coach-e2e/e2e.mjs`. See `scripts/coach-e2e/README.md` for what each phase proves.", "");
  if (r.promptVersion || r.model) {
    out.push(`- Prompt version: \`${r.promptVersion ?? "-"}\`; model label: \`${r.model ?? "-"}\``);
  }
  if (r.load) out.push(`- Load average (1 min): start ${r.load.start ?? "-"}, end ${r.load.end ?? "-"}`);
  if (r.promptVersion || r.model || r.load) out.push("");
  out.push("## Checks", "", "| Phase | Check | Result | Detail |", "|---|---|---|---|");
  for (const c of checks) {
    out.push(`| ${cell(c.phase)} | ${cell(c.name)} | ${c.pass ? "pass" : "**FAIL**"} | ${cell(c.detail)} |`);
  }
  out.push("");
  if (r.latencies) {
    out.push("## Latency (client-observed, explain request to response)", "");
    out.push(latencyLine("live", r.latencies.live), latencyLine("review", r.latencies.review));
    if (r.latencies.review_cached) out.push(latencyLine("review, cached", r.latencies.review_cached));
    if (r.latencies.unavailable) out.push(latencyLine("503 after engine stop", r.latencies.unavailable));
    out.push("");
  }
  if (r.limitations && r.limitations.length) {
    out.push("## Accepted limitations (epic #52), as observed", "", "| Id | Observed | Matches the documented behaviour |", "|---|---|---|");
    for (const l of r.limitations) out.push(`| ${cell(l.id)} | ${cell(l.observed)} | ${l.matches ? "yes" : "**no**"} |`);
    out.push("");
  }
  if (r.logSummary) {
    const s = r.logSummary;
    out.push("## API log (counts only)", "");
    out.push(`- \`coach explanation\` lines: ${s.explanations} (llm ${s.bySource?.llm ?? 0}, llm_retry ${s.bySource?.llm_retry ?? 0}, template ${s.bySource?.template ?? 0}; cached ${s.cached})`);
    out.push(`- \`coach unavailable\` lines: ${s.unavailable}; grounding failures: ${s.groundingFailed}`);
    out.push("");
  }
  if (r.screenshots && r.screenshots.length) {
    out.push("## Screenshots", "");
    for (const f of r.screenshots) out.push(`- [${f}](${f})`);
    out.push("");
  }
  return out.join("\n");
}

/** `PROMPT_VERSION = "..."` out of api/coach/prompt.py's source, or null. */
export function promptVersionFrom(source) {
  const m = String(source).match(/^PROMPT_VERSION\s*=\s*"([^"]+)"/m);
  return m ? m[1] : null;
}
