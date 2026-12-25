// Tests for the pure helpers of the coach E2E (#62).
//
//   node --test scripts/coach-e2e/lib.test.mjs     (npm run test:coach-e2e)
//
// No browser, engine, server, Docker or network: every helper is a function
// of its arguments.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import {
  ALLOWED_ORIGINS,
  COACH_RECHECK_MS,
  cacheRowsConsistent,
  checkNoOverlap,
  checkOrigins,
  containsSecret,
  expectRecheck,
  expectedLabel,
  isLoopbackUrl,
  labelMatches,
  liveCallsFollowDecisions,
  parseCoachLog,
  parseEnv,
  percentile,
  promptVersionFrom,
  renderReport,
  sanitize,
  scrub,
  throwawayIdentity,
} from "./lib.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..", "..");

// --- checkOrigins ---------------------------------------------------------

test("checkOrigins: the app and the local Supabase are allowed", () => {
  assert.deepEqual(ALLOWED_ORIGINS, ["http://localhost:3100", "http://127.0.0.1:54321"]);
  const v = checkOrigins([
    "http://localhost:3100/play",
    "http://localhost:3100/api/coach/status",
    "http://127.0.0.1:54321/auth/v1/token?grant_type=password",
  ]);
  assert.deepEqual(v, []);
});

test("checkOrigins: websockets count by their http origin", () => {
  const v = checkOrigins([
    "ws://localhost:3100/_next/webpack-hmr",
    "ws://127.0.0.1:54321/realtime/v1/websocket?apikey=x",
  ]);
  assert.deepEqual(v, []);
  const bad = checkOrigins(["wss://abcdefghijklmnopqrst.supabase.co/realtime/v1/websocket"]);
  assert.equal(bad.length, 1);
  assert.equal(bad[0].reason, "production supabase");
});

test("checkOrigins: data:, blob: and about: are not network requests", () => {
  assert.deepEqual(checkOrigins(["data:image/png;base64,AAAA", "blob:http://localhost:3100/x", "about:blank"]), []);
});

test("checkOrigins: any request to the engine port is a violation", () => {
  for (const url of ["http://127.0.0.1:8090/health", "http://localhost:8090/generate", "http://[::1]:8090/"]) {
    const v = checkOrigins([url]);
    assert.equal(v.length, 1, url);
    assert.equal(v[0].reason, "engine");
  }
});

test("checkOrigins: the configured ENGINE_URL host:port is a violation even on another port", () => {
  const v = checkOrigins(["http://127.0.0.1:9999/health"], { engineUrl: "http://127.0.0.1:9999" });
  assert.equal(v.length, 1);
  assert.equal(v[0].reason, "engine");
});

test("checkOrigins: production Supabase and other hosts are violations", () => {
  const v = checkOrigins([
    "https://abcdefghijklmnopqrst.supabase.co/auth/v1/user",
    "https://fonts.example.com/x.woff2",
  ]);
  assert.deepEqual(v.map((x) => x.reason), ["production supabase", "non-loopback"]);
});

test("checkOrigins: a loopback origin that is not allowed is a violation (the API port direct)", () => {
  const v = checkOrigins(["http://localhost:8011/api/coach/status", "http://127.0.0.1:3100/play"]);
  assert.deepEqual(v.map((x) => x.reason), ["unexpected origin", "unexpected origin"]);
});

test("checkOrigins: a malformed URL is a violation, never silently skipped", () => {
  const v = checkOrigins(["not a url"]);
  assert.equal(v.length, 1);
  assert.equal(v[0].reason, "unparseable");
});

test("checkOrigins: violations carry the origin, not the full URL (no tokens in reports)", () => {
  const v = checkOrigins(["https://evil.example/path?access_token=abc"]);
  assert.equal(v[0].origin, "https://evil.example");
  assert.ok(!JSON.stringify(v).includes("access_token"));
});

// --- isLoopbackUrl --------------------------------------------------------

test("isLoopbackUrl", () => {
  for (const u of ["http://127.0.0.1:54321", "http://localhost:8090", "http://[::1]:1"]) assert.equal(isLoopbackUrl(u), true, u);
  for (const u of ["https://x.supabase.co", "http://localhost.evil.example", "http://127.0.0.1.evil.example", "nope", "", undefined]) {
    assert.equal(isLoopbackUrl(u), false, String(u));
  }
});

// --- labels ---------------------------------------------------------------

test("expectedLabel mirrors lib/play/coach.ts explanationLabel (conservative: either flag means AI)", () => {
  assert.equal(expectedLabel({ source: "llm", ai: true }), "AI-written");
  assert.equal(expectedLabel({ source: "llm_retry", ai: true }), "AI-written");
  assert.equal(expectedLabel({ source: "template", ai: false }), "Summary");
  assert.equal(expectedLabel({ source: "template", ai: true }), "AI-written");
  assert.equal(expectedLabel({ source: "llm", ai: false }), "AI-written");
});

test("labelMatches: review needs the footnote exactly when AI-written", () => {
  assert.equal(labelMatches({ source: "llm", ai: true }, "AI-written", true), true);
  assert.equal(labelMatches({ source: "llm", ai: true }, "AI-written", false), false);
  assert.equal(labelMatches({ source: "template", ai: false }, "Summary", false), true);
  assert.equal(labelMatches({ source: "template", ai: false }, "Summary", true), false);
  assert.equal(labelMatches({ source: "template", ai: false }, "AI-written", false), false);
  assert.equal(labelMatches({ source: "llm_retry", ai: true }, "Summary", true), false);
});

test("labelMatches: the live note has no footnote, so null skips that check", () => {
  assert.equal(labelMatches({ source: "llm", ai: true }, "AI-written", null), true);
  assert.equal(labelMatches({ source: "template", ai: false }, "Summary", null), true);
  assert.equal(labelMatches({ source: "template", ai: false }, "AI-written", null), false);
});

test("labelMatches: whitespace around the shown tag is ignored", () => {
  assert.equal(labelMatches({ source: "llm", ai: true }, "  AI-written\n", null), true);
});

// --- parseCoachLog --------------------------------------------------------

const line = (o) => JSON.stringify({ ts: "2026-12-25T10:00:00.000Z", level: "INFO", ...o });

test("parseCoachLog: counts by source, cached, grounding failures and 503s", () => {
  const lines = [
    "[api] INFO:     Uvicorn running on http://127.0.0.1:8011",
    `[api] ${line({ logger: "api.coach.service", msg: "coach explanation", source: "llm", cached: false, mode: "live", elapsed_s: 1.1 })}`,
    line({ logger: "api.coach.service", msg: "coach explanation", source: "llm", cached: true, mode: "review", elapsed_s: 0.02 }),
    line({ logger: "api.coach.service", msg: "coach explanation", source: "llm_retry", cached: false, mode: "review", elapsed_s: 3.2 }),
    line({ logger: "api.coach.service", msg: "coach explanation", source: "template", cached: false, mode: "review", elapsed_s: 5 }),
    line({ logger: "api.coach.grounding", msg: "coach grounding failed", attempt: 0 }),
    line({ logger: "api.coach.service", level: "WARNING", msg: "coach unavailable", mode: "live", error: "EngineUnavailable" }),
    line({ logger: "api.coach.service", level: "WARNING", msg: "coach unavailable", mode: "review", error: "EngineUnavailable" }),
    line({ logger: "api.coach.engine", level: "WARNING", msg: "coach engine: unavailable at <EngineClient>" }),
    line({ logger: "api.request", msg: "coach explanation", source: "llm" }),
    "{ not json",
    "",
  ];
  const s = parseCoachLog(lines);
  assert.equal(s.explanations, 4);
  assert.deepEqual(s.bySource, { llm: 2, llm_retry: 1, template: 1 });
  assert.equal(s.cached, 1);
  assert.deepEqual(s.byMode, { live: 1, review: 3 });
  assert.equal(s.groundingFailed, 1);
  assert.equal(s.unavailable, 2);
  assert.equal(s.engineStateChanges, 1);
  assert.deepEqual(s.elapsed.live, [1.1]);
});

test("parseCoachLog: accepts one string with newlines", () => {
  const s = parseCoachLog(`${line({ logger: "api.coach.service", msg: "coach explanation", source: "template", cached: true, mode: "review" })}\nnoise\n`);
  assert.equal(s.explanations, 1);
  assert.equal(s.cached, 1);
});

test("parseCoachLog: keeps no text or ids from the lines", () => {
  const s = parseCoachLog([line({ logger: "api.coach.service", msg: "coach explanation", source: "llm", cached: false, mode: "live", decision_id: "0b5e5c4c-6a3d-4d8f-9a55-1c2d3e4f5a6b" })]);
  assert.ok(!JSON.stringify(s).includes("0b5e5c4c"));
});

// --- containsSecret -------------------------------------------------------

test("containsSecret: string and Buffer haystacks, boolean only", () => {
  assert.equal(containsSecret("Bearer abc123def", "abc123def"), true);
  assert.equal(containsSecret(Buffer.from("xx abc123def yy"), "abc123def"), true);
  assert.equal(containsSecret("nothing here", "abc123def"), false);
  assert.equal(containsSecret(null, "abc123def"), false);
  assert.equal(containsSecret(undefined, "abc123def"), false);
});

test("containsSecret: refuses a short or empty secret (it would match by accident)", () => {
  assert.throws(() => containsSecret("x", ""));
  assert.throws(() => containsSecret("x", "short"));
});

// --- sanitize ---------------------------------------------------------------

test("sanitize: clean text passes and is returned unchanged", () => {
  const text = "# Coach E2E\n\n| P1 | pass |\nlatency p50 1.10 s\nthe two shared test users are unchanged\n";
  assert.equal(sanitize(text, { words: [] }), text);
});

test("sanitize: refuses emails, UUIDs, JWTs, home paths and the shared test-user names", () => {
  const cases = {
    email: "user coach-e2e-ab12@potluck.local",
    uuid: "decision 0b5e5c4c-6a3d-4d8f-9a55-1c2d3e4f5a6b",
    jwt: "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk",
    "home path": "log at /Users/someone/code/x",
    "home path ": "log at /home/someone/x",
    "test user": "player2 was untouched",
  };
  for (const [name, text] of Object.entries(cases)) {
    assert.throws(() => sanitize(text, { words: [] }), /refusing to write/, name);
  }
});

test("sanitize: refuses the local user and host names and any extra word (e.g. the key)", () => {
  assert.throws(() => sanitize("ran on LaptopName today", { words: ["laptopname"] }), /local user or host/);
  assert.throws(() => sanitize("key 0123456789abcdef0123456789abcdef", { words: [], extra: ["0123456789abcdef0123456789abcdef"] }), /refusing/);
});

test("sanitize: the error never echoes the offending text", () => {
  try {
    sanitize("mail me at someone@example.com", { words: [] });
    assert.fail("should throw");
  } catch (e) {
    assert.ok(!String(e.message).includes("someone@example.com"));
  }
});

test("sanitize: words shorter than 3 characters are ignored (they would match everything)", () => {
  assert.equal(sanitize("a b", { words: ["a", "ab"] }), "a b");
});

// --- recheck --------------------------------------------------------------

test("COACH_RECHECK_MS mirrors lib/play/coachLive.ts", () => {
  const src = readFileSync(join(ROOT, "lib/play/coachLive.ts"), "utf8");
  const m = src.match(/export const COACH_RECHECK_MS = ([0-9_]+);/);
  assert.ok(m, "COACH_RECHECK_MS not found in coachLive.ts");
  assert.equal(COACH_RECHECK_MS, Number(m[1].replace(/_/g, "")));
});

test("expectRecheck: true only at or after 30 s", () => {
  assert.equal(expectRecheck(1_000, 1_000 + 29_999), false);
  assert.equal(expectRecheck(1_000, 1_000 + 30_000), true);
  assert.equal(expectRecheck(null, 99_999), false);
});

// --- ordering helpers -------------------------------------------------------

test("checkNoOverlap: sequential requests pass, overlapping ones are reported", () => {
  assert.deepEqual(checkNoOverlap([{ start: 0, end: 10 }, { start: 10, end: 20 }, { start: 25, end: 30 }]), []);
  const v = checkNoOverlap([{ start: 0, end: 10 }, { start: 5, end: 12 }]);
  assert.equal(v.length, 1);
  assert.deepEqual(v[0], { index: 1, overlapsWith: 0 });
});

test("checkNoOverlap: an unfinished request (end null) overlaps everything after it", () => {
  assert.equal(checkNoOverlap([{ start: 0, end: null }, { start: 50, end: 60 }]).length, 1);
});

test("checkNoOverlap: order of input does not matter", () => {
  assert.deepEqual(checkNoOverlap([{ start: 10, end: 20 }, { start: 0, end: 10 }]), []);
});

test("liveCallsFollowDecisions: each live explain is sent after its decision POST returned", () => {
  const decisions = [{ id: "d1", respondedAt: 100 }, { id: "d2", respondedAt: 300 }];
  assert.deepEqual(
    liveCallsFollowDecisions(decisions, [{ decisionId: "d1", sentAt: 101 }, { decisionId: "d2", sentAt: 350 }]),
    { ok: true, early: [], unknown: [], duplicates: [] },
  );
  const r = liveCallsFollowDecisions(decisions, [
    { decisionId: "d1", sentAt: 99 },
    { decisionId: "zz", sentAt: 400 },
    { decisionId: "d2", sentAt: 301 },
    { decisionId: "d2", sentAt: 302 },
  ]);
  assert.equal(r.ok, false);
  assert.deepEqual(r.early, ["d1"]);
  assert.deepEqual(r.unknown, ["zz"]);
  assert.deepEqual(r.duplicates, ["d2"]);
});

// --- env and identity -----------------------------------------------------

test("parseEnv: KEY=value lines, export prefix, quotes, comments", () => {
  const env = parseEnv([
    "# comment",
    "SUPABASE_URL=http://127.0.0.1:54321",
    'export SUPABASE_SERVICE_ROLE_KEY="svc"',
    "QUOTED='single'",
    "EMPTY=",
    "  SPACED=yes",
    "not a line",
    "",
  ].join("\n"));
  assert.deepEqual(env, {
    SUPABASE_URL: "http://127.0.0.1:54321",
    SUPABASE_SERVICE_ROLE_KEY: "svc",
    QUOTED: "single",
    EMPTY: "",
    SPACED: "yes",
  });
});

test("parseEnv: a later line wins, like the shell", () => {
  assert.deepEqual(parseEnv("A=1\nA=2\n"), { A: "2" });
});

test("throwawayIdentity: a coach-e2e user on the local domain, never a shared test user", () => {
  const id = throwawayIdentity(Buffer.from("0a1b2c3d", "hex"));
  assert.equal(id.username, "coach_e2e_0a1b2c3d");
  assert.equal(id.email, "coach-e2e-0a1b2c3d@potluck.local");
  assert.match(id.password, /^e2e-[A-Za-z0-9_-]{16,}$/);
  assert.notEqual(id.username, "player1");
  const other = throwawayIdentity(Buffer.from("0a1b2c3d", "hex"));
  assert.notEqual(other.password, id.password);
});

// --- percentile / report ----------------------------------------------------

test("percentile: nearest-rank on a copy; empty is null", () => {
  const xs = [3, 1, 2, 4];
  assert.equal(percentile(xs, 50), 2);
  assert.equal(percentile(xs, 95), 4);
  assert.deepEqual(xs, [3, 1, 2, 4]);
  assert.equal(percentile([], 50), null);
});

test("renderReport: phase table, verdict, latencies and limitations; passes sanitize", () => {
  const md = renderReport({
    date: "2026-12-26",
    promptVersion: "v3",
    model: "smollm2-1.7b-instruct-q8",
    load: { start: 1.2, end: 2.5 },
    checks: [
      { phase: "P1", name: "status has exactly one key", pass: true },
      { phase: "P2", name: "note tag matches source", pass: false, detail: "1 of 4 mismatched" },
    ],
    latencies: { live: [1.1, 0.9, 1.4], review: [2.0, 3.1] },
    limitations: [{ id: "L1", observed: "button visible after stop; explain 503; coach hidden", matches: true }],
    screenshots: ["p1-live-off.png"],
    logSummary: { explanations: 3, bySource: { llm: 2, llm_retry: 0, template: 1 }, cached: 1, unavailable: 1, groundingFailed: 0 },
  });
  assert.match(md, /^# Coach E2E — 2026-12-26/m);
  assert.match(md, /\*\*FAIL\*\*: 1 of 2 checks failed/);
  assert.match(md, /\| P1 \| status has exactly one key \| pass \|/);
  assert.match(md, /\| P2 \| note tag matches source \| \*\*FAIL\*\* \| 1 of 4 mismatched \|/);
  assert.match(md, /live.*p50 1\.10 s/);
  assert.match(md, /L1/);
  assert.match(md, /p1-live-off\.png/);
  assert.equal(sanitize(md, { words: [] }), md);
});

test("renderReport: an all-pass run says PASS", () => {
  const md = renderReport({ date: "2026-12-26", checks: [{ phase: "P1", name: "x", pass: true }] });
  assert.match(md, /\*\*PASS\*\*: 1 of 1 checks passed/);
});

test("renderReport: pipes and newlines in details cannot break the table", () => {
  const md = renderReport({ date: "d", checks: [{ phase: "P1", name: "a|b", pass: false, detail: "x\ny|z" }] });
  assert.match(md, /\| P1 \| a\\\|b \| \*\*FAIL\*\* \| x y\\\|z \|/);
});

// --- scrub ------------------------------------------------------------------

test("scrub: replaces what sanitize refuses, so a crash message can be reported", () => {
  const raw = "POST http://localhost:3100/api/play/hands/0b5e5c4c-6a3d-4d8f-9a55-1c2d3e4f5a6b failed for coach-e2e-ab@potluck.local at /Users/someone/x.mjs:10 with eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk";
  const out = scrub(raw, { words: [] });
  assert.equal(sanitize(out, { words: [] }), out);
  assert.match(out, /<uuid>/);
  assert.match(out, /<email>/);
  assert.match(out, /<home>/);
  assert.match(out, /<jwt>/);
});

test("scrub: removes local words and secrets case-insensitively, and caps length", () => {
  const out = scrub("Key ABCDEF0123456789 on MyHost", { words: ["myhost"], extra: ["abcdef0123456789"] });
  assert.equal(out, "Key <redacted> on <redacted>");
  assert.ok(scrub("x".repeat(1000), { words: [] }).length <= 300);
});

// --- cacheRowsConsistent ------------------------------------------------------

const R = (decisionId, mode, status, source, cached = false) => ({ decisionId, mode, status, source, cached });

test("cacheRowsConsistent: one row per AI answer, templates may or may not be stored", () => {
  const responses = [
    R("a", "review", 200, "llm"),
    R("a", "review", 200, "llm", true),
    R("b", "review", 200, "template"),
    R("c", "live", 200, "llm_retry"),
  ];
  const rows = [
    { decisionId: "a", mode: "review", promptVersion: "v3" },
    { decisionId: "c", mode: "live", promptVersion: "v3" },
  ];
  assert.deepEqual(cacheRowsConsistent(responses, rows, "v3"), { ok: true, problems: [] });
  rows.push({ decisionId: "b", mode: "review", promptVersion: "v3" });
  assert.deepEqual(cacheRowsConsistent(responses, rows, "v3"), { ok: true, problems: [] });
});

test("cacheRowsConsistent: a missing AI row, a row for a 503, or a stale prompt version fail", () => {
  const responses = [R("a", "review", 200, "llm"), R("d", "review", 503)];
  const r1 = cacheRowsConsistent(responses, [], "v3");
  assert.equal(r1.ok, false);
  assert.match(r1.problems.join(";"), /review: 0 rows for 1 AI answers/);
  const r2 = cacheRowsConsistent(responses, [
    { decisionId: "a", mode: "review", promptVersion: "v3" },
    { decisionId: "d", mode: "review", promptVersion: "v3" },
  ], "v3");
  assert.equal(r2.ok, false);
  assert.match(r2.problems.join(";"), /row for a decision that never got a 200 \(review\)/);
  const r3 = cacheRowsConsistent(responses, [{ decisionId: "a", mode: "review", promptVersion: "v2" }], "v3");
  assert.equal(r3.ok, false);
  assert.match(r3.problems.join(";"), /prompt_version/);
});

test("cacheRowsConsistent: the same decision in both modes is two keys", () => {
  const responses = [R("a", "live", 200, "llm"), R("a", "review", 200, "llm")];
  const rows = [{ decisionId: "a", mode: "live", promptVersion: "v3" }];
  const r = cacheRowsConsistent(responses, rows, "v3");
  assert.equal(r.ok, false);
  assert.match(r.problems.join(";"), /review: 0 rows/);
});

test("promptVersionFrom: reads PROMPT_VERSION from api/coach/prompt.py", () => {
  assert.equal(promptVersionFrom('x = 1\nPROMPT_VERSION = "coach-prompt:v9"\n'), "coach-prompt:v9");
  assert.equal(promptVersionFrom("nothing"), null);
  const real = promptVersionFrom(readFileSync(join(ROOT, "api/coach/prompt.py"), "utf8"));
  assert.match(real, /^coach-prompt:v\d+$/);
});
