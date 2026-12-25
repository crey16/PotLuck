// The coach end-to-end run (#62). Started by run.sh, which has already run
// every guard and written the engine key file. Do not run this directly.
//
// Drives the real engine (`engine serve`, 127.0.0.1:8090), `npm run
// dev:local` and installed Google Chrome (playwright-core) through phases
// P1-P7 of the #62 Plan, then writes results/<date>/report.{md,json} and
// screenshots. Every exit path goes through one cleanup: the throwaway user
// is deleted (all its rows cascade from auth.users), the app and engine
// process groups are killed and the key file is removed.
//
// Environment (from run.sh): COACH_E2E_KEY_FILE, COACH_E2E_ENGINE_DIR,
// COACH_E2E_MODEL. Optional: COACH_E2E_CHROME (a Chrome/Chromium executable
// instead of the installed Google Chrome), COACH_E2E_HEADED=1.
import { spawn, execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync, createWriteStream } from "node:fs";
import net from "node:net";
import os from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";

import {
  cacheRowsConsistent,
  checkNoOverlap,
  checkOrigins,
  containsSecret,
  expectRecheck,
  isLoopbackUrl,
  labelMatches,
  liveCallsFollowDecisions,
  parseCoachLog,
  parseEnv,
  promptVersionFrom,
  renderReport,
  sanitize,
  scrub,
  throwawayIdentity,
} from "./lib.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..", "..");
const LOCAL = join(HERE, ".local");
const APP = "http://localhost:3100";
const ENGINE_PORT = 8090;
const ENGINE_URL = `http://127.0.0.1:${ENGINE_PORT}`;
const DB_CONTAINER = "supabase_db_potluck-local";
const DEFAULT_MODEL_LABEL = "smollm2-1.7b-instruct-q8";
const AI_FOOTNOTE_START = "Written by an AI model";
const FAILED_LINE = "Couldn't load an explanation right now.";

const KEY_FILE = process.env.COACH_E2E_KEY_FILE;
const ENGINE_DIR = process.env.COACH_E2E_ENGINE_DIR;
const MODEL_DIR = process.env.COACH_E2E_MODEL || "models/smollm2-1.7b-instruct-q8";
if (!KEY_FILE || !ENGINE_DIR) {
  console.error("coach-e2e: start this through scripts/coach-e2e/run.sh");
  process.exit(2);
}
const KEY = readFileSync(KEY_FILE, "utf8").trim();
const localEnv = parseEnv(readFileSync(join(ROOT, ".env.localdev"), "utf8"));
const SUPABASE_URL = localEnv.SUPABASE_URL;
const API_PORT = Number(localEnv.API_PORT || 8011);
if (!isLoopbackUrl(SUPABASE_URL) || !isLoopbackUrl(localEnv.DATABASE_URL)) {
  console.error("coach-e2e: REFUSED: SUPABASE_URL / DATABASE_URL in .env.localdev are not loopback");
  process.exit(2);
}
const PROMPT_VERSION = promptVersionFrom(readFileSync(join(ROOT, "api/coach/prompt.py"), "utf8"));
const MODEL_LABEL = (process.env.ENGINE_MODEL || "").trim().slice(0, 128) || DEFAULT_MODEL_LABEL;

const DATE = new Date().toISOString().slice(0, 10);
const RESULTS = join(HERE, "results", DATE);

// --------------------------------------------------------------------------
// Report state
// --------------------------------------------------------------------------

const checks = [];
const screenshots = [];
const limitations = [];
const latencies = { live: [], review: [], review_cached: [], unavailable: [] };
const load = { start: round2(os.loadavg()[0]), end: null };
let identity = null;
let userId = null;

function round2(x) {
  return Math.round(x * 100) / 100;
}

function check(phase, name, pass, detail = "") {
  checks.push({ phase, name, pass: Boolean(pass), detail: detail ? scrubbed(detail) : "" });
  console.log(`${pass ? "  ok  " : "  FAIL"} ${phase} ${name}${detail ? ` (${scrubbed(detail)})` : ""}`);
}

function scrubbed(text) {
  return scrub(text, { extra: [KEY, identity?.email, identity?.password, userId].filter(Boolean) });
}

function log(msg) {
  console.log(`coach-e2e: ${msg}`);
}

// --------------------------------------------------------------------------
// Processes: each child in its own process group; one cleanup kills them all
// --------------------------------------------------------------------------

const children = new Set();

function spawnGroup(cmd, args, { cwd, env, logFile }) {
  const out = createWriteStream(logFile, { flags: "w", mode: 0o600 });
  const child = spawn(cmd, args, { cwd, env, detached: true, stdio: ["ignore", "pipe", "pipe"] });
  child.stdout.pipe(out);
  child.stderr.pipe(out);
  child.logFile = logFile;
  child.exited = new Promise((resolve) => child.on("exit", resolve));
  children.add(child);
  child.on("exit", () => children.delete(child));
  return child;
}

async function killGroup(child, { graceMs = 15_000 } = {}) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  try {
    process.kill(-child.pid, "SIGTERM");
  } catch {
    return;
  }
  const done = await Promise.race([child.exited.then(() => true), sleep(graceMs).then(() => false)]);
  if (!done) {
    try {
      process.kill(-child.pid, "SIGKILL");
    } catch {
      // already gone
    }
    await child.exited;
  }
}

function portOpen(port) {
  return new Promise((resolve) => {
    const s = net.connect({ host: "127.0.0.1", port });
    s.once("connect", () => {
      s.destroy();
      resolve(true);
    });
    s.once("error", () => resolve(false));
  });
}

async function waitFor(what, fn, { timeoutMs = 60_000, intervalMs = 250 } = {}) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    let value;
    try {
      value = await fn();
    } catch {
      value = undefined;
    }
    if (value) return value;
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${what}`);
    await sleep(intervalMs);
  }
}

function childEnv({ withEngine }) {
  const env = { ...process.env };
  for (const k of Object.keys(env)) {
    if (k.startsWith("ENGINE_") && k !== "ENGINE_MODEL") delete env[k];
    if (k.startsWith("COACH_E2E_")) delete env[k];
  }
  if (withEngine) {
    env.ENGINE_URL = ENGINE_URL;
    env.ENGINE_API_KEY = KEY;
  }
  return env;
}

// --- engine ----------------------------------------------------------------

let engine = null;
let engineStarts = 0;

async function engineHealthy() {
  const r = await fetch(`${ENGINE_URL}/health`, { headers: { authorization: `Bearer ${KEY}` }, signal: AbortSignal.timeout(1000) });
  if (r.status !== 200) return false;
  const body = await r.json();
  return body.status === "ok";
}

async function startEngine() {
  engineStarts += 1;
  log(`starting the engine (start ${engineStarts})`);
  const env = { ...childEnv({ withEngine: false }), ENGINE_API_KEY: KEY };
  engine = spawnGroup("./build/engine", ["serve", MODEL_DIR, "--port", String(ENGINE_PORT), "--api-key-env", "ENGINE_API_KEY"], {
    cwd: ENGINE_DIR,
    env,
    logFile: join(LOCAL, `engine-${engineStarts}.log`),
  });
  await waitFor("engine /health", engineHealthy, { timeoutMs: 60_000, intervalMs: 500 });
  // One warm-up call, server-side, so the first live note is not the cold one.
  const t = Date.now();
  const r = await fetch(`${ENGINE_URL}/generate`, {
    method: "POST",
    headers: { authorization: `Bearer ${KEY}`, "content-type": "application/json" },
    body: JSON.stringify({ messages: [{ role: "user", content: "Say ok." }], max_tokens: 1 }),
    signal: AbortSignal.timeout(30_000),
  });
  await r.arrayBuffer();
  log(`engine healthy; warm-up ${r.status} in ${((Date.now() - t) / 1000).toFixed(2)} s`);
  return Date.now();
}

async function stopEngine() {
  log("stopping the engine (SIGTERM)");
  await killGroup(engine);
  await waitFor("port 8090 closed", async () => !(await portOpen(ENGINE_PORT)), { timeoutMs: 20_000 });
  engine = null;
  return Date.now();
}

// --- app (dev:local) -------------------------------------------------------

let app = null;
const appLogs = [];

async function startApp({ withEngine, phase }) {
  log(`starting dev:local (${withEngine ? "with" : "WITHOUT"} ENGINE_*)`);
  const logFile = join(LOCAL, `dev-${phase}.log`);
  appLogs.push(logFile);
  app = spawnGroup("bash", ["scripts/localdb/dev.sh"], { cwd: ROOT, env: childEnv({ withEngine }), logFile });
  await waitFor("the API health route", async () => (await fetch(`http://127.0.0.1:${API_PORT}/api/health`)).status === 200, { timeoutMs: 180_000, intervalMs: 1000 });
  await waitFor("Next /login", async () => (await fetch(`${APP}/login`, { signal: AbortSignal.timeout(120_000) })).status === 200, { timeoutMs: 300_000, intervalMs: 2000 });
  log("dev:local is up");
}

async function stopApp() {
  log("stopping dev:local");
  await killGroup(app);
  await waitFor("ports 3100 and the API closed", async () => !(await portOpen(3100)) && !(await portOpen(API_PORT)), { timeoutMs: 30_000 });
  app = null;
}

// --------------------------------------------------------------------------
// Local DB and local Auth (loopback only; checked at the top)
// --------------------------------------------------------------------------

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function sql(query) {
  return execFileSync("docker", ["exec", DB_CONTAINER, "psql", "-U", "postgres", "-tA", "-F", "|", "-c", query], { encoding: "utf8" }).trim();
}

function uuidLiteral(id) {
  if (!UUID_RE.test(id)) throw new Error("not a uuid");
  return `'${id}'`;
}

const USER_TABLES = ["profiles", "attempts", "skill_stats", "user_daily_activity", "play_sessions", "play_hands", "play_decisions", "coach_explanations"];

function userRowCounts(id) {
  const counts = {};
  for (const t of USER_TABLES) {
    const col = t === "profiles" ? "id" : "user_id";
    counts[t] = Number(sql(`select count(*) from public.${t} where ${col} = ${uuidLiteral(id)}`));
  }
  return counts;
}

function sharedUsersSnapshot() {
  const rows = sql(
    "select p.id, p.xp, " +
      "(select count(*) from public.play_decisions d where d.user_id = p.id), " +
      "(select count(*) from public.attempts a where a.user_id = p.id), " +
      "(select count(*) from public.coach_explanations c where c.user_id = p.id) " +
      "from public.profiles p join auth.users u on u.id = p.id " +
      "where u.email in ('player1@potluck.local', 'player2@potluck.local') order by u.email",
  );
  return rows;
}

async function authAdmin(method, path, body) {
  const key = localEnv.SUPABASE_SERVICE_ROLE_KEY;
  const r = await fetch(`${SUPABASE_URL}/auth/v1${path}`, {
    method,
    headers: { apikey: key, authorization: `Bearer ${key}`, "content-type": "application/json" },
    body: body && JSON.stringify(body),
  });
  const text = await r.text();
  if (!r.ok) throw new Error(`auth admin ${method} -> ${r.status}`);
  return text ? JSON.parse(text) : {};
}

async function createThrowawayUser() {
  identity = throwawayIdentity();
  const created = await authAdmin("POST", "/admin/users", {
    email: identity.email,
    password: identity.password,
    email_confirm: true,
    user_metadata: { username: identity.username, display_name: "Coach E2E" },
  });
  userId = created.id ?? created.user?.id;
  if (!UUID_RE.test(userId ?? "")) throw new Error("could not create the throwaway user");
  log(`created throwaway user ${identity.username}`);
}

async function passwordToken() {
  const r = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
    method: "POST",
    headers: { apikey: localEnv.NEXT_PUBLIC_SUPABASE_ANON_KEY, "content-type": "application/json" },
    body: JSON.stringify({ email: identity.email, password: identity.password }),
  });
  if (!r.ok) throw new Error(`password grant -> ${r.status}`);
  return (await r.json()).access_token;
}

// --------------------------------------------------------------------------
// Browser: one context, every request recorded
// --------------------------------------------------------------------------

let browser = null;
let context = null;
const allUrls = [];
const explains = []; // {decisionId, mode, sentAt, status, respondedAt, body, page}
const decisionPosts = []; // {id, verdict, handId, sentAt, respondedAt, status}
const statusCalls = []; // {at, status, body}
let keySeenInBrowser = false;

/** An explain is settled once a 200's body is parsed, or at once for any other outcome. */
const settled = (rec) => rec.done || (rec.status !== null && rec.status !== 200);

function attachRecorders(ctx) {
  ctx.on("page", (page) => page.on("websocket", (ws) => allUrls.push(ws.url())));
  ctx.on("request", (req) => {
    allUrls.push(req.url());
    const url = new URL(req.url());
    if (url.pathname === "/api/coach/explain" && req.method() === "POST") {
      let body = {};
      try {
        body = JSON.parse(req.postData() || "{}");
      } catch {
        // recorded as unknown
      }
      const rec = { decisionId: body.decision_id, mode: body.mode, sentAt: Date.now(), status: null, respondedAt: null, body: null };
      explains.push(rec);
      req._e2e = rec;
    } else if (/^\/api\/play\/hands\/[^/]+\/decisions$/.test(url.pathname) && req.method() === "POST") {
      const rec = { id: null, verdict: null, handId: decodeURIComponent(url.pathname.split("/")[4]), sentAt: Date.now(), respondedAt: null, status: null };
      decisionPosts.push(rec);
      req._e2e = rec;
    }
  });
  ctx.on("requestfailed", (req) => {
    if (req._e2e && req._e2e.status === null) {
      req._e2e.status = "failed";
      req._e2e.respondedAt = Date.now();
      req._e2e.done = true;
    }
  });
  ctx.on("response", async (res) => {
    const req = res.request();
    const rec = req._e2e;
    const at = Date.now();
    const url = new URL(res.url());
    const status = res.status();
    // Status first: a body the page never reads (the coach client ignores a
    // 503's body) is never fetched, and res.body() would wait for it forever.
    if (rec) {
      rec.status = status;
      rec.respondedAt = at;
    }
    const headers = JSON.stringify(await res.allHeaders().catch(() => ({})));
    if (containsSecret(headers, KEY)) keySeenInBrowser = true;
    const buf = await Promise.race([res.body().catch(() => null), sleep(5000).then(() => null)]);
    if (containsSecret(buf, KEY)) keySeenInBrowser = true;
    let json = null;
    try {
      json = buf ? JSON.parse(buf.toString("utf8")) : null;
    } catch {
      json = null;
    }
    if (url.pathname === "/api/coach/status") statusCalls.push({ at, status, body: json });
    if (rec) {
      if ("mode" in rec) rec.body = json;
      else if (json) {
        rec.id = json.id ?? null;
        rec.verdict = json.verdict ?? null;
      }
      rec.done = true;
    }
  });
}

async function newPage() {
  const page = await context.newPage();
  page.setDefaultTimeout(20_000);
  return page;
}

async function shot(page, name) {
  mkdirSync(RESULTS, { recursive: true });
  const file = `${name}.png`;
  await page.screenshot({ path: join(RESULTS, file), fullPage: false });
  screenshots.push(file);
}

async function signIn(page) {
  await page.goto(`${APP}/login?next=/play`);
  await page.locator("#email").fill(identity.email);
  await page.locator("#password").fill(identity.password);
  await page.locator('form button[type="submit"]').click();
  await page.waitForURL((u) => new URL(u).pathname === "/play", { timeout: 30_000 });
}

// --- /play helpers ---------------------------------------------------------

const toggle = (page) => page.getByRole("button", { name: /^Coach notes:/ });
const coachNote = (page) => page.locator('.note:has(.note-title:text-is("Coach"))');
const nextHandButton = (page) => page.locator(".pt-endbar button", { hasText: "Next hand" });

async function lastStatusAfter(t, timeoutMs = 20_000) {
  return waitFor("a coach status response", () => statusCalls.find((s) => s.at >= t), { timeoutMs });
}

async function startTraining(page) {
  const start = page.getByRole("button", { name: /Start training/ });
  await start.waitFor({ state: "visible", timeout: 60_000 });
  await waitFor("solves loaded", () => start.isEnabled(), { timeoutMs: 60_000 });
  await start.click();
  await page.locator(".opts button").first().waitFor({ state: "visible", timeout: 60_000 });
}

async function handOver(page) {
  const b = nextHandButton(page);
  return (await b.count()) > 0 && (await b.isVisible()) && (await b.isEnabled());
}

/**
 * Play the current hand to the end. Checks/calls every postflop decision so
 * the hand reaches the river (the most graded decisions). `fast` uses only
 * keys with no waiting; otherwise `afterDecision(rec)` runs once each
 * decision's POST has returned. `stopAfter` stops mid-hand after N decisions.
 */
async function playHand(page, { fast = false, afterDecision = null, stopAfter = Infinity, timeoutMs = 180_000 } = {}) {
  const first = decisionPosts.length;
  const deadline = Date.now() + timeoutMs;
  let seen = first;
  while (!(await handOver(page))) {
    if (Date.now() > deadline) throw new Error("hand did not finish in time");
    if (decisionPosts.length - first >= stopAfter) {
      await waitFor("the decision save", () => decisionPosts.slice(first).every((d) => d.done), { timeoutMs: 15_000 });
      return decisionPosts.slice(first);
    }
    const seeFlop = page.getByRole("button", { name: /See the flop/ });
    const pre = page.locator(".opts button:not([disabled])");
    if ((await seeFlop.count()) && (await seeFlop.isEnabled())) {
      if (fast) await page.keyboard.press("n");
      else await seeFlop.click();
    } else if ((await pre.count()) && !(await page.locator(".opts + .fb").count())) {
      if (fast) await page.keyboard.press("1");
      else await pre.first().click();
    } else {
      await page.keyboard.press("c"); // check/call, or skip playback
    }
    if (!fast && decisionPosts.length > seen) {
      const rec = decisionPosts[decisionPosts.length - 1];
      seen = decisionPosts.length;
      await waitFor("the decision POST response", () => rec.done, { timeoutMs: 15_000 });
      if (afterDecision) await afterDecision(rec);
    }
    await sleep(fast ? 40 : 150);
  }
  await waitFor("every decision save", () => decisionPosts.slice(first).every((d) => d.done), { timeoutMs: 15_000 });
  return decisionPosts.slice(first);
}

async function dealNext(page) {
  await nextHandButton(page).click();
  await page.locator(".opts button").first().waitFor({ state: "visible", timeout: 60_000 });
  return Date.now();
}

/** Wait for the live explain for `decisionId`, then for the note to show it. */
async function awaitLiveNote(page, decisionId, { requestTimeoutMs = 3000 } = {}) {
  const rec = await waitFor("the live explain request", () => explains.find((e) => e.mode === "live" && e.decisionId === decisionId), { timeoutMs: requestTimeoutMs }).catch(() => null);
  if (!rec) return { rec: null };
  await waitFor("the live explain response", () => settled(rec), { timeoutMs: 10_000 });
  if (rec.status !== 200) return { rec };
  latencies.live.push((rec.respondedAt - rec.sentAt) / 1000);
  const note = coachNote(page);
  await note.waitFor({ state: "visible", timeout: 5000 }).catch(() => null);
  const shownText = (await note.locator('p[role="status"]').textContent().catch(() => "")) ?? "";
  const tag = (await note.locator(".tag").textContent().catch(() => "")) ?? "";
  return { rec, shownText: shownText.trim(), tag };
}

// --- review helpers ---------------------------------------------------------

const explainButton = (page) => page.getByRole("button", { name: /^(Explain this decision|Explaining…|Try again)$/ });

async function gotoReview(page, handId) {
  await page.goto(`${APP}/play/history/${encodeURIComponent(handId)}`);
  await page.getByText(/^Decision \d+ of \d+/).waitFor({ timeout: 30_000 });
}

async function decisionPosition(page) {
  const t = await page.getByText(/^Decision \d+ of \d+/).textContent();
  const m = t.match(/Decision (\d+) of (\d+)/);
  return { index: Number(m[1]), total: Number(m[2]) };
}

async function selectDecision(page, wanted) {
  for (let i = 0; i < 40; i += 1) {
    const { index } = await decisionPosition(page);
    if (index === wanted) return;
    await page.getByRole("button", { name: index < wanted ? /Next ›/ : /‹ Prev/ }).click();
  }
  throw new Error(`could not select decision ${wanted}`);
}

/** Select the first decision (not in `exclude`) that shows an Explain button; its index or null. */
async function selectExplainable(page, exclude = new Set()) {
  await explainButton(page).first().waitFor({ state: "visible", timeout: 5000 }).catch(() => null);
  const { total } = await decisionPosition(page);
  for (let i = 1; i <= total; i += 1) {
    if (exclude.has(i)) continue;
    await selectDecision(page, i);
    if (await explainButton(page).count()) return i;
  }
  return null;
}

async function coachUiCount(page) {
  return (await explainButton(page).count()) + (await coachNote(page).count()) + (await page.getByText(FAILED_LINE).count());
}

/** Click Explain on the selected decision and read what the page shows. */
async function explainSelected(page) {
  const before = explains.length;
  await explainButton(page).click();
  const rec = await waitFor("the review explain request", () => explains.slice(before).find((e) => e.mode === "review"), { timeoutMs: 5000 });
  await waitFor("the review explain response", () => settled(rec), { timeoutMs: 20_000 });
  if (rec.status !== 200) return { rec };
  const note = coachNote(page);
  await note.waitFor({ state: "visible", timeout: 5000 });
  const tag = ((await note.locator(".tag").textContent()) ?? "").trim();
  const hasFootnote = (await note.getByText(AI_FOOTNOTE_START).count()) > 0;
  return { rec, tag, hasFootnote };
}

// --------------------------------------------------------------------------
// Phases
// --------------------------------------------------------------------------

const state = {};

async function p1(pageA) {
  const t = Date.now();
  await signIn(pageA);
  // PlayShell asks for status once the session is created (Start training).
  await startTraining(pageA);
  const st = await lastStatusAfter(t);
  check("P1", "status answers 200 {available:true}", st.status === 200 && st.body?.available === true, JSON.stringify(st.body));
  check("P1", "status JSON has exactly one key", st.body && Object.keys(st.body).length === 1, Object.keys(st.body ?? {}).join(","));
  const tg = toggle(pageA);
  await tg.waitFor({ state: "visible", timeout: 10_000 });
  check("P1", "toggle reads \"Coach notes: Off\"", ((await tg.textContent()) ?? "").trim() === "Coach notes: Off");
  check("P1", "toggle has aria-pressed=false", (await tg.getAttribute("aria-pressed")) === "false");
  const before = explains.length;
  let graded = [];
  for (let hand = 0; hand < 3 && graded.length < 3; hand += 1) {
    if (hand > 0) await dealNext(pageA);
    const ds = await playHand(pageA);
    graded = graded.concat(ds.filter((d) => d.verdict && d.verdict !== "ungraded"));
    state.p1HandId = ds[0]?.handId ?? state.p1HandId;
  }
  check("P1", "at least 3 graded decisions played", graded.length >= 3, `${graded.length} graded`);
  check("P1", "zero /api/coach/explain requests with live notes off", explains.length === before, `${explains.length - before} requests`);
  check("P1", "no coach note shown", (await coachNote(pageA).count()) === 0);
  await shot(pageA, "p1-live-off");
}

async function p2(pageA) {
  await toggle(pageA).click();
  check("P2", "toggle switches to \"Coach notes: On\"", ((await toggle(pageA).textContent()) ?? "").trim() === "Coach notes: On" && (await toggle(pageA).getAttribute("aria-pressed")) === "true");
  await pageA.reload();
  await startTraining(pageA);
  await toggle(pageA).waitFor({ state: "visible", timeout: 15_000 });
  const cookie = (await context.cookies(APP)).find((c) => c.name === "potluck_coach_live");
  check("P2", "cookie potluck_coach_live=1 survives a reload", cookie?.value === "1" && ((await toggle(pageA).textContent()) ?? "").includes("On"));

  // Hand 1, at a normal pace: one live note per decision, label matches source.
  const liveStart = explains.length;
  let mismatched = 0;
  let notes = 0;
  let unavailable = 0;
  const ds1 = await playHand(pageA, {
    afterDecision: async (d) => {
      if (!d.verdict || d.verdict === "ungraded") return;
      const r = await awaitLiveNote(pageA, d.id);
      if (!r.rec) return;
      if (r.rec.status === 503) unavailable += 1;
      if (r.rec.status !== 200) return;
      notes += 1;
      if (!labelMatches(r.rec.body, r.tag, null) || r.shownText !== r.rec.body.text.trim()) mismatched += 1;
    },
  });
  state.p2HandId = ds1[0]?.handId;
  const gradedIds = ds1.filter((d) => d.verdict && d.verdict !== "ungraded").map((d) => d.id);
  const live1 = explains.slice(liveStart).filter((e) => e.mode === "live");
  check("P2", "one live explain per graded decision (normal pace)", live1.length === gradedIds.length && gradedIds.every((id) => live1.some((e) => e.decisionId === id)), `${live1.length} calls for ${gradedIds.length} graded decisions`);
  const order = liveCallsFollowDecisions(decisionPosts.map((d) => ({ id: d.id, respondedAt: d.respondedAt })), live1.map((e) => ({ decisionId: e.decisionId, sentAt: e.sentAt })));
  check("P2", "each live explain is sent after its decision POST returned", order.ok, JSON.stringify({ early: order.early.length, unknown: order.unknown.length, dup: order.duplicates.length }));
  check("P2", "every note's tag and text match its response", notes > 0 && mismatched === 0, `${notes} notes, ${mismatched} mismatched`);
  check("P2", "no live explain was over budget (503) at a normal pace (L2)", unavailable === 0, `${unavailable} x 503`);
  check("P2", "the last note is still shown on the hand-complete screen", (await coachNote(pageA).count()) === 1);
  if (notes) await shot(pageA, "p2-live-note");

  // Hand 2, fast, keyboard only: play is never blocked, only the latest shows.
  await dealNext(pageA);
  const fastStart = explains.length;
  const fastDecStart = decisionPosts.length;
  const ds2 = await playHand(pageA, { fast: true });
  const lastGraded = [...ds2].reverse().find((d) => d.verdict && d.verdict !== "ungraded");
  const live2 = explains.slice(fastStart).filter((e) => e.mode === "live");
  const blockedFree = decisionPosts.slice(fastDecStart).some((d) => live2.some((e) => e.sentAt < d.sentAt && (e.respondedAt === null || e.respondedAt > d.sentAt)));
  check("P2", "fast play: a decision was saved while a live note was still pending (play never waits)", blockedFree || live2.length <= 1, `${live2.length} live calls for ${ds2.length} decisions`);
  check("P2", "fast play: at most one live call per decision (latest-only gate)", new Set(live2.map((e) => e.decisionId)).size === live2.length);
  if (lastGraded) {
    const r = await awaitLiveNote(pageA, lastGraded.id, { requestTimeoutMs: 10_000 });
    const shown = ((await coachNote(pageA).locator('p[role="status"]').textContent().catch(() => "")) ?? "").trim();
    check("P2", "fast play: the note shown is the latest decision's", r.rec?.status === 200 && shown === r.rec.body.text.trim(), r.rec ? `status ${r.rec.status}` : "no request for the last decision");
  }

  // Hand 3: one decision with a note, then toggle off mid-hand.
  await dealNext(pageA);
  const ds3 = await playHand(pageA, { stopAfter: 1 });
  if (ds3[0]?.verdict && ds3[0].verdict !== "ungraded") await awaitLiveNote(pageA, ds3[0].id);
  await toggle(pageA).click();
  const offAt = Date.now();
  check("P2", "toggling off hides the note at once", (await coachNote(pageA).count()) === 0);
  await playHand(pageA);
  await sleep(1500);
  check("P2", "no live explain is sent after toggling off", !explains.some((e) => e.mode === "live" && e.sentAt > offAt));
}

async function p3(pageB) {
  await pageB.goto(`${APP}/play/history`);
  const link = pageB.locator(`a[href="/play/history/${encodeURIComponent(state.p1HandId)}"]`);
  await link.first().waitFor({ timeout: 15_000 }).catch(() => null);
  check("P3", "the history list links the played hand", (await link.count()) > 0);
  await gotoReview(pageB, state.p1HandId);
  await explainButton(pageB).first().waitFor({ state: "visible", timeout: 8000 }).catch(() => null);
  const { total } = await decisionPosition(pageB);
  const reviewStart = explains.length;
  const explained = [];
  let labelsOk = 0;
  let sawSummary = false;
  for (let i = 1; i <= total && explained.length < 4; i += 1) {
    await selectDecision(pageB, i);
    if (!(await explainButton(pageB).count())) continue; // ungraded: no coach
    const loadingSeen = pageB.getByRole("button", { name: "Explaining…" }).waitFor({ timeout: 2000 }).then(() => true).catch(() => false);
    const r = await explainSelected(pageB);
    if (r.rec.status !== 200) {
      check("P3", `review explain ${i} answered 200`, false, `status ${r.rec.status}`);
      continue;
    }
    latencies[r.rec.body.cached ? "review_cached" : "review"].push((r.rec.respondedAt - r.rec.sentAt) / 1000);
    explained.push({ index: i, decisionId: r.rec.decisionId });
    if (labelMatches(r.rec.body, r.tag, r.hasFootnote)) labelsOk += 1;
    if (i === 1 || explained.length === 1) {
      check("P3", "\"Explaining…\" is shown while the request runs", await loadingSeen);
      await shot(pageB, "p3-review-note");
    }
    if (!r.rec.body.ai && !sawSummary) {
      sawSummary = true;
      await shot(pageB, "p3-review-summary");
    }
  }
  state.p3Explained = explained;
  check("P3", "3-4 decisions explained", explained.length >= 3, `${explained.length}`);
  check("P3", "every label and footnote matches source", labelsOk === explained.length, `${labelsOk}/${explained.length}`);
  const reqs = explains.slice(reviewStart).map((e) => ({ start: e.sentAt, end: e.respondedAt }));
  check("P3", "review explain requests never overlap", checkNoOverlap(reqs).length === 0);

  const beforeRevisit = explains.length;
  await selectDecision(pageB, explained[0].index);
  await coachNote(pageB).waitFor({ state: "visible", timeout: 3000 }).catch(() => null);
  check("P3", "revisiting an explained decision sends no request", explains.length === beforeRevisit && (await coachNote(pageB).count()) === 1);

  await pageB.reload();
  await pageB.getByText(/^Decision \d+ of \d+/).waitFor();
  await selectDecision(pageB, explained[0].index);
  const again = await explainSelected(pageB);
  check("P3", "after a reload the same decision comes back cached:true", again.rec.status === 200 && again.rec.body.cached === true);
  if (again.rec.status === 200) latencies.review_cached.push((again.rec.respondedAt - again.rec.sentAt) / 1000);

  const rows = sql(`select decision_id, mode, prompt_version from public.coach_explanations where user_id = ${uuidLiteral(userId)}`)
    .split("\n").filter(Boolean).map((l) => {
      const [decisionId, mode, promptVersion] = l.split("|");
      return { decisionId, mode, promptVersion };
    });
  const consistency = cacheRowsConsistent(explains.map((e) => ({ decisionId: e.decisionId, mode: e.mode, status: e.status, source: e.body?.source })), rows, PROMPT_VERSION);
  check("P3", "local coach_explanations rows match the answers (by mode, current prompt_version)", consistency.ok, consistency.problems.join("; "));
}

async function p4(pageA, pageB) {
  // Tab A: /play mid-hand, toggle on. Tab B: a review with Explain visible.
  if (((await toggle(pageA).textContent()) ?? "").includes("Off")) await toggle(pageA).click();
  await dealNext(pageA);
  await playHand(pageA, { stopAfter: 1 });
  await gotoReview(pageB, state.p2HandId);
  if ((await selectExplainable(pageB)) === null) throw new Error("tab B shows no Explain button before the stop");
  // Let any live note still in flight from tab A finish first, so its row is
  // not mistaken for one written during the outage.
  await waitFor("in-flight explains to settle", () => explains.every(settled), { timeoutMs: 15_000 });
  const rowsBefore = Number(sql(`select count(*) from public.coach_explanations where user_id = ${uuidLiteral(userId)}`));

  const t0 = await stopEngine();
  state.engineStoppedAt = t0;

  // (a) L1: the button is still there; the explain gets a 503 and every coach control goes.
  const a = await explainSelected(pageB);
  const aWithin = (a.rec.sentAt - t0) / 1000;
  check("P4", "(a) Explain after the stop returns 503", a.rec.status === 503, `status ${a.rec.status}, ${aWithin.toFixed(1)} s after stop`);
  if (a.rec.status === 503) latencies.unavailable.push((a.rec.respondedAt - a.rec.sentAt) / 1000);
  await waitFor("coach UI hidden in tab B", async () => (await coachUiCount(pageB)) === 0, { timeoutMs: 5000 }).catch(() => null);
  check("P4", "(a) every coach control in the review disappears, with no error text", (await coachUiCount(pageB)) === 0);
  await shot(pageB, "p4-review-hidden");
  limitations.push({ id: "L1", observed: `review button still shown ${aWithin.toFixed(1)} s after the stop; the explain got ${a.rec.status} and the coach UI hid`, matches: a.rec.status === 503 && (await coachUiCount(pageB)) === 0 });

  // (b) tab A: the next decision's live note 503s; the toggle goes; play goes on.
  const decStart = decisionPosts.length;
  const liveStart = explains.length;
  await pageA.bringToFront();
  const ds = await playHand(pageA);
  const live = explains.slice(liveStart).filter((e) => e.mode === "live");
  const lost = live.find((e) => e.status === 503);
  check("P4", "(b) the live explain after the stop returns 503", Boolean(lost), `${live.length} live calls: ${live.map((e) => e.status).join(",")}`);
  check("P4", "(b) the toggle disappears and no note is shown", (await toggle(pageA).count()) === 0 && (await coachNote(pageA).count()) === 0);
  check("P4", "(b) play is unaffected: every decision saved (201)", ds.length > 0 && decisionPosts.slice(decStart).every((d) => d.status === 201), decisionPosts.slice(decStart).map((d) => d.status).join(","));
  state.lostAt = lost?.respondedAt ?? Date.now();
  state.p4bDealtAt = await dealNext(pageA);
  // If that deal was already >= 30 s after the 503, PlayShell re-checked (engine
  // still down) and restarted its 30 s clock at about this moment.
  state.recheckedWhileDown = expectRecheck(state.lostAt, state.p4bDealtAt);
  if (state.recheckedWhileDown) state.lostAt = state.p4bDealtAt;
  check("P4", "(b) the next hand deals", true);
  await shot(pageA, "p4-play-hidden");

  // (c) a fresh /play and a fresh review: status false, nothing drawn.
  const pageC = await newPage();
  state.pageC = pageC;
  const t = Date.now();
  await pageC.goto(`${APP}/play`);
  await startTraining(pageC);
  const st = await lastStatusAfter(t);
  check("P4", "(c) a fresh page's status is {available:false}", st.body?.available === false, JSON.stringify(st.body));
  await sleep(1000);
  check("P4", "(c) no toggle on a fresh /play", (await toggle(pageC).count()) === 0);
  const pageD = await newPage();
  await gotoReview(pageD, state.p1HandId);
  await sleep(1500);
  check("P4", "(c) no Explain button on a fresh review", (await coachUiCount(pageD)) === 0);
  await pageD.close();
  const rowsAfter = Number(sql(`select count(*) from public.coach_explanations where user_id = ${uuidLiteral(userId)}`));
  check("P4", "(c) no row was written for the outage", rowsAfter === rowsBefore, `${rowsBefore} -> ${rowsAfter}`);
}

async function p5(pageA, pageB) {
  const upAt = await startEngine();
  const pageC = state.pageC;

  // Review: once the 5 s down TTL is over, a reload brings the button back.
  await sleep(Math.max(0, upAt + 6000 - Date.now()));
  await gotoReview(pageB, state.p1HandId);
  check("P5", "after a reload the review's Explain button is back", (await selectExplainable(pageB)) !== null);
  const earlier = state.p3Explained?.[0];
  if (earlier) {
    await selectDecision(pageB, earlier.index);
    const r = await explainSelected(pageB);
    check("P5", "a decision explained before the outage comes back cached:true", r.rec.status === 200 && r.rec.body.cached === true, `status ${r.rec.status}`);
  }
  // A decision never explained in review mode (the P2 hand: its one review
  // attempt was the 503 in P4, which stored nothing) must get a fresh answer.
  await gotoReview(pageB, state.p2HandId);
  const fresh = await selectExplainable(pageB);
  if (fresh === null) {
    check("P5", "a new decision gets a fresh answer (cached:false)", false, "no explainable decision found");
  } else {
    const r = await explainSelected(pageB);
    check("P5", "a new decision gets a fresh answer (cached:false)", r.rec.status === 200 && r.rec.body.cached === false, `status ${r.rec.status}`);
    if (r.rec.status === 200) latencies.review.push((r.rec.respondedAt - r.rec.sentAt) / 1000);
  }

  // Tab A: the hand dealt < 30 s after the 503 has no toggle; the first hand
  // dealt >= 30 s later re-checks and brings it back, still On.
  await pageA.bringToFront();
  const early = (await toggle(pageA).count()) === 0;
  check("P5", "tab A: the hand dealt < 30 s after the 503 (or after a re-check while down) still has no toggle", early, state.recheckedWhileDown ? "that deal re-checked while the engine was down" : `dealt ${((state.p4bDealtAt - state.lostAt) / 1000).toFixed(1)} s after`);
  await playHand(pageA);
  await sleep(Math.max(0, state.lostAt + 30_500 - Date.now()));
  const dealtAt = await dealNext(pageA);
  await toggle(pageA).waitFor({ state: "visible", timeout: 10_000 }).catch(() => null);
  const back = (await toggle(pageA).count()) > 0 && ((await toggle(pageA).textContent()) ?? "").includes("On");
  check("P5", "tab A: the first hand dealt >= 30 s later brings the toggle back, still On", back && expectRecheck(state.lostAt, dealtAt));
  let noteBack = false;
  await playHand(pageA, {
    stopAfter: 3,
    afterDecision: async (d) => {
      if (noteBack || !d.verdict || d.verdict === "ungraded") return;
      const r = await awaitLiveNote(pageA, d.id);
      noteBack = r.rec?.status === 200 && (await coachNote(pageA).count()) === 1;
    },
  });
  check("P5", "tab A: its next graded decision gets a note", noteBack);
  limitations.push({ id: "L1 (re-check)", observed: `toggle hidden on the hand dealt ${((state.p4bDealtAt - state.lostAt) / 1000).toFixed(0)} s after the 503; back on the hand dealt ${((dealtAt - state.lostAt) / 1000).toFixed(0)} s after`, matches: early && back });
  await shot(pageA, "p5-play-back");

  // Tab C (loaded while the engine was down): L3, hidden until a reload.
  await pageC.bringToFront();
  await playHand(pageC);
  await dealNext(pageC);
  await sleep(1000);
  const stillHidden = (await toggle(pageC).count()) === 0;
  check("P5", "tab C (L3): the toggle stays hidden over new hands", stillHidden);
  await pageC.reload();
  await startTraining(pageC);
  await toggle(pageC).waitFor({ state: "visible", timeout: 15_000 }).catch(() => null);
  const reloadBack = (await toggle(pageC).count()) > 0;
  check("P5", "tab C (L3): a reload brings the toggle back", reloadBack);
  limitations.push({ id: "L3", observed: `a page loaded while the engine was down kept the toggle hidden over a new hand (${stillHidden ? "yes" : "no"}); a reload brought it back (${reloadBack ? "yes" : "no"})`, matches: stillHidden && reloadBack });

  // Optional: a network failure shows the friendly per-row line and Try again.
  const pageE = await newPage();
  await gotoReview(pageE, state.p2HandId);
  if ((await selectExplainable(pageE)) !== null) {
    await pageE.route("**/api/coach/explain", (route) => route.abort());
    await explainButton(pageE).first().click();
    await pageE.getByText(FAILED_LINE).waitFor({ timeout: 10_000 }).catch(() => null);
    check("P5", "a network failure shows \"Couldn't load an explanation right now.\" and Try again", (await pageE.getByText(FAILED_LINE).count()) === 1 && (await pageE.getByRole("button", { name: "Try again" }).count()) === 1);
    await shot(pageE, "p5-review-failed");
    await pageE.unroute("**/api/coach/explain");
  }
  await pageE.close();
}

async function scanStaticBundle() {
  // `next dev` (Next 16) writes its browser bundle to .next/dev/static; a
  // production build uses .next/static.
  const dir = [join(ROOT, ".next", "dev", "static"), join(ROOT, ".next", "static")].find(existsSync) ?? join(ROOT, ".next", "static");
  let keyFound = false;
  let portFound = 0;
  const walk = (d) => {
    for (const name of readdirSync(d)) {
      const p = join(d, name);
      if (statSync(p).isDirectory()) walk(p);
      else {
        const buf = readFileSync(p);
        if (buf.includes(KEY)) keyFound = true;
        if (/(^|[^0-9])8090([^0-9]|$)/.test(buf.toString("latin1"))) portFound += 1;
      }
    }
  };
  if (existsSync(dir)) walk(dir);
  return { exists: existsSync(dir), keyFound, portFound };
}

async function p6() {
  const bundle = await scanStaticBundle();
  check("X", "engine key in no file of the browser bundle (.next/dev/static)", bundle.exists && !bundle.keyFound);
  check("X", "\"8090\" in no file of the browser bundle (.next/dev/static)", bundle.exists && bundle.portFound === 0, `${bundle.portFound} files`);

  await context.close();
  context = null;
  await stopApp();
  await startApp({ withEngine: false, phase: "p6-no-engine" });
  check("P6", "the engine is still running (the server must ignore it)", await portOpen(ENGINE_PORT));

  context = await browser.newContext({ viewport: { width: 900, height: 1000 }, serviceWorkers: "block" });
  attachRecorders(context);
  await context.addCookies([{ name: "potluck_coach_live", value: "1", url: APP }]);
  const page = await newPage();
  const t = Date.now();
  await signIn(page);
  await startTraining(page);
  const st = await lastStatusAfter(t);
  check("P6", "status is {available:false} with ENGINE_URL unset", st.body?.available === false && Object.keys(st.body).length === 1, JSON.stringify(st.body));
  await sleep(1000);
  check("P6", "no toggle, even with the cookie set to 1", (await toggle(page).count()) === 0);
  const before = explains.length;
  const ds = await playHand(page);
  check("P6", "a hand plays with zero explain calls", ds.length > 0 && explains.length === before);
  await shot(page, "p6-no-engine-play");
  await gotoReview(page, ds[0].handId);
  await sleep(1500);
  check("P6", "no Explain button in review", (await coachUiCount(page)) === 0);

  const token = await passwordToken();
  const tt = Date.now();
  const r = await fetch(`${APP}/api/coach/explain`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify({ decision_id: ds[0].id, mode: "review" }),
  });
  const body = await r.json().catch(() => null);
  const ms = Date.now() - tt;
  check("P6", "a direct POST /api/coach/explain returns 503 coach_unavailable at once", r.status === 503 && body?.reason === "coach_unavailable" && ms < 1500, `${r.status} in ${ms} ms`);
}

async function crossChecks() {
  const violations = checkOrigins(allUrls, { engineUrl: ENGINE_URL });
  const engineHits = violations.filter((v) => v.reason === "engine").length;
  check("X", "the browser never contacted the engine", engineHits === 0, `${engineHits}`);
  check("X", "the browser contacted only the app and the local Supabase", violations.length === 0, [...new Set(violations.map((v) => `${v.reason}`))].join(","));
  check("X", "the engine key appears in no response body or header the browser received", !keySeenInBrowser);
  const logText = appLogs.filter(existsSync).map((f) => readFileSync(f, "utf8")).join("\n");
  check("X", "the engine key is not in the dev:local log", !containsSecret(logText, KEY));
  const texts = explains.filter((e) => e.status === 200 && e.body?.text).map((e) => e.body.text.trim().slice(0, 60)).filter((t) => t.length >= 20);
  check("X", "no model text is in the API log", !texts.some((t) => logText.includes(t)), `${texts.length} texts checked`);
  return parseCoachLog(logText);
}

// --------------------------------------------------------------------------
// Main: every path ends in cleanup()
// --------------------------------------------------------------------------

let sharedBefore = null;
let cleaned = false;

async function cleanup() {
  if (cleaned) return;
  cleaned = true;
  log("cleanup");
  try {
    if (browser) await browser.close();
  } catch {
    // keep going
  }
  if (userId) {
    try {
      const counts = userRowCounts(userId);
      const total = Object.values(counts).reduce((a, b) => a + b, 0);
      check("P7", "the run's rows appeared in the LOCAL db (positive proof)", counts.play_decisions > 0, `${total} rows across ${USER_TABLES.length} tables`);
      const decisionIds = sql(`select id from public.play_decisions where user_id = ${uuidLiteral(userId)}`).split("\n").filter(Boolean);
      await authAdmin("DELETE", `/admin/users/${userId}`);
      const after = userRowCounts(userId);
      const left = Object.values(after).reduce((a, b) => a + b, 0);
      const actionsLeft = decisionIds.length
        ? Number(sql(`select count(*) from public.play_decision_actions where decision_id in (${decisionIds.map(uuidLiteral).join(",")})`))
        : 0;
      check("P7", "the throwaway user is deleted with every row (cascade)", left === 0 && actionsLeft === 0, `${left + actionsLeft} rows left`);
    } catch (e) {
      check("P7", "the throwaway user is deleted", false, e.message);
    }
  }
  await killGroup(app);
  await killGroup(engine);
  for (const c of [...children]) await killGroup(c);
  rmSync(KEY_FILE, { force: true });
  check("P7", "the engine key file is removed", !existsSync(KEY_FILE));
  if (sharedBefore !== null) {
    try {
      check("P7", "the two shared test users are unchanged", sharedUsersSnapshot() === sharedBefore);
    } catch (e) {
      check("P7", "the two shared test users are unchanged", false, e.message);
    }
  }
  const busy = [];
  for (const p of [3100, API_PORT, ENGINE_PORT]) if (await portOpen(p)) busy.push(p);
  check("P7", "ports 3100, the API port and 8090 are free", busy.length === 0, busy.join(","));
}

function writeReport(logSummary) {
  load.end = round2(os.loadavg()[0]);
  const report = { date: DATE, promptVersion: PROMPT_VERSION, model: MODEL_LABEL, load, checks, latencies, limitations, screenshots, logSummary };
  const words = { extra: [KEY, identity?.email, identity?.password, userId].filter(Boolean) };
  mkdirSync(RESULTS, { recursive: true });
  const md = sanitize(renderReport(report), words);
  const json = sanitize(`${JSON.stringify(report, null, 2)}\n`, words);
  writeFileSync(join(RESULTS, "report.md"), md);
  writeFileSync(join(RESULTS, "report.json"), json);
  const pngBytes = screenshots.reduce((n, f) => n + statSync(join(RESULTS, f)).size, 0);
  log(`report: scripts/coach-e2e/results/${DATE}/report.md (${screenshots.length} screenshots, ${(pngBytes / 1e6).toFixed(2)} MB)`);
}

async function main() {
  mkdirSync(LOCAL, { recursive: true, mode: 0o700 });
  const { chromium } = await import("playwright-core");
  sharedBefore = sharedUsersSnapshot();
  await createThrowawayUser();
  await startEngine();
  await startApp({ withEngine: true, phase: "engine" });
  browser = await chromium.launch({
    headless: process.env.COACH_E2E_HEADED !== "1",
    ...(process.env.COACH_E2E_CHROME ? { executablePath: process.env.COACH_E2E_CHROME } : { channel: "chrome" }),
  });
  context = await browser.newContext({ viewport: { width: 900, height: 1000 }, serviceWorkers: "block" });
  attachRecorders(context);
  const pageA = await newPage();
  const pageB = await newPage();
  const phases = [
    ["P1", () => p1(pageA)],
    ["P2", () => p2(pageA)],
    ["P3", () => p3(pageB)],
    ["P4", () => p4(pageA, pageB)],
    ["P5", () => p5(pageA, pageB)],
    ["P6", () => p6()],
  ];
  for (const [name, run] of phases) {
    log(`--- ${name}`);
    try {
      await run();
    } catch (e) {
      check(name, `${name} ran to the end`, false, e.message);
      log(`${name} crashed; skipping the remaining phases`);
      break;
    }
  }
}

let logSummary = null;
let exitCode = 0;
const onSignal = async () => {
  check("P7", "run was not interrupted", false, "interrupted by a signal");
  await cleanup();
  process.exit(130);
};
process.on("SIGINT", onSignal);
process.on("SIGTERM", onSignal);

try {
  await main();
  logSummary = await crossChecks();
} catch (e) {
  check("setup", "setup completed", false, e.message);
} finally {
  await cleanup();
  try {
    writeReport(logSummary);
  } catch (e) {
    console.error(`coach-e2e: report not written: ${e.message}`);
    exitCode = 1;
  }
}
const failed = checks.filter((c) => !c.pass).length;
log(failed ? `${failed} of ${checks.length} checks FAILED` : `all ${checks.length} checks passed`);
process.exit(failed || exitCode ? 1 : 0);
