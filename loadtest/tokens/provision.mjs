#!/usr/bin/env node
// Test accounts and access tokens for the authenticated load-test scenarios.
//
//   node loadtest/tokens/provision.mjs create --count 50   # once per test project
//   node loadtest/tokens/provision.mjs tokens --count 50   # right before every run
//
// Talks ONLY to the Supabase project named by LOADTEST_SUPABASE_URL — never
// to NEXT_PUBLIC_SUPABASE_URL / SUPABASE_URL, which in this repo's .env.local
// are production. It refuses to run if LOADTEST_SUPABASE_URL is the project
// the repo's .env.local is configured with, or a ref in
// LOADTEST_FORBID_SUPABASE_REFS.
//
// Environment (export it from a file OUTSIDE the repo, or a password manager):
//   LOADTEST_SUPABASE_URL               https://<test-ref>.supabase.co
//   LOADTEST_SUPABASE_ANON_KEY          the test project's anon key (tokens)
//   LOADTEST_SUPABASE_SERVICE_ROLE_KEY  the test project's service role key (create only)
//   LOADTEST_PASSWORD                   shared password of the loadtest accounts
//   LOADTEST_EMAIL_TEMPLATE             default "loadtest-{n}@potluck-loadtest.invalid"
//   LOADTEST_FORBID_SUPABASE_REFS       comma-separated refs that are production
//
// `create` uses the Auth admin API with email_confirm=true, so no mail is sent
// and the .invalid addresses are fine. The 0001 migration's on_auth_user_created
// trigger creates each profiles row; usernames are loadtest_<n>.
//
// `tokens` signs each account in (password grant) and writes ONLY the access
// tokens — not refresh tokens, not passwords — to loadtest/tokens/tokens.json
// (git-ignored, mode 0600). Access tokens expire after the project's JWT
// expiry (1h by default), which bounds the damage if the file leaks; k6
// refuses tokens that would expire mid-run.
//
// Supabase Auth rate-limits sign-ins per IP (Dashboard → Authentication →
// Rate Limits). --delay-ms paces requests; raise the limit on the TEST
// project rather than running from many IPs.

import { existsSync, readFileSync, realpathSync, writeFileSync, chmodSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");

function arg(name, fallback) {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 ? process.argv[index + 1] : fallback;
}

function die(message) {
  console.error(`[provision] ${message}`);
  process.exit(2);
}

function refOf(url) {
  const match = /^https:\/\/([a-z0-9]+)\.supabase\.(co|in)\/?$/i.exec(String(url || "").trim());
  return match ? match[1].toLowerCase() : null;
}

/** The project the app itself is configured with — production in this repo. */
function appProjectRefs() {
  const refs = new Set();
  const candidates = [join(REPO, ".env.local")];
  // A git worktree usually has no .env.local of its own; the main checkout's
  // is the one that names production.
  try {
    const common = execFileSync("git", ["rev-parse", "--path-format=absolute", "--git-common-dir"], {
      cwd: REPO,
      encoding: "utf8",
    }).trim();
    candidates.push(join(dirname(common), ".env.local"));
  } catch {
    // not a git checkout: the repo-root file and the env list still apply
  }
  for (const file of candidates) {
    if (!existsSync(file)) continue;
    const text = readFileSync(realpathSync(file), "utf8");
    for (const line of text.split(/\r?\n/)) {
      const match = /^\s*(?:export\s+)?(NEXT_PUBLIC_SUPABASE_URL|SUPABASE_URL)\s*=\s*"?([^"\s]+)"?/.exec(line);
      if (match && refOf(match[2])) refs.add(refOf(match[2]));
    }
  }
  return refs;
}

const command = process.argv[2];
if (!["create", "tokens"].includes(command)) {
  die("usage: provision.mjs <create|tokens> [--count N] [--start 1] [--delay-ms 250] [--out path]");
}

const url = String(process.env.LOADTEST_SUPABASE_URL || "").replace(/\/+$/, "");
const ref = refOf(url);
if (!ref) {
  die(
    "LOADTEST_SUPABASE_URL must be https://<ref>.supabase.co for a NON-production test " +
      "project. (This script never falls back to NEXT_PUBLIC_SUPABASE_URL.)",
  );
}
const forbidden = new Set([
  ...appProjectRefs(),
  ...String(process.env.LOADTEST_FORBID_SUPABASE_REFS || "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean),
]);
if (forbidden.has(ref)) {
  die(
    `${ref} is the project this repo's .env.local (or LOADTEST_FORBID_SUPABASE_REFS) ` +
      "points at — production. Load tests never touch production. Create a separate " +
      "Supabase project for load testing.",
  );
}

const COUNT = Number(arg("count", 10));
const START = Number(arg("start", 1));
const DELAY = Number(arg("delay-ms", 250));
const OUT = resolve(arg("out", join(HERE, "tokens.json")));
const TEMPLATE = process.env.LOADTEST_EMAIL_TEMPLATE || "loadtest-{n}@potluck-loadtest.invalid";
const PASSWORD = process.env.LOADTEST_PASSWORD || "";
if (!PASSWORD) die("LOADTEST_PASSWORD is not set (shared password of the loadtest accounts)");
if (!Number.isInteger(COUNT) || COUNT < 1) die("--count must be a positive integer");

const email = (n) => TEMPLATE.replace("{n}", String(n).padStart(4, "0"));
const pause = () => new Promise((done) => setTimeout(done, DELAY));

async function create() {
  const key = process.env.LOADTEST_SUPABASE_SERVICE_ROLE_KEY;
  if (!key) die("LOADTEST_SUPABASE_SERVICE_ROLE_KEY is required for create");
  let made = 0;
  let existed = 0;
  for (let n = START; n < START + COUNT; n += 1) {
    const res = await fetch(`${url}/auth/v1/admin/users`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({
        email: email(n),
        password: PASSWORD,
        email_confirm: true,
        user_metadata: { username: `loadtest_${n}`, display_name: `Load test ${n}` },
      }),
    });
    if (res.ok) made += 1;
    else if (res.status === 422 || res.status === 409) existed += 1; // already registered
    else die(`create ${email(n)} failed: ${res.status} ${(await res.text()).slice(0, 200)}`);
    await pause();
  }
  console.log(`[provision] project ${ref}: created ${made}, already existed ${existed}`);
}

async function tokens() {
  const anon = process.env.LOADTEST_SUPABASE_ANON_KEY;
  if (!anon) die("LOADTEST_SUPABASE_ANON_KEY is required for tokens");
  const out = [];
  for (let n = START; n < START + COUNT; n += 1) {
    const res = await fetch(`${url}/auth/v1/token?grant_type=password`, {
      method: "POST",
      headers: { apikey: anon, "Content-Type": "application/json" },
      body: JSON.stringify({ email: email(n), password: PASSWORD }),
    });
    if (!res.ok) {
      die(
        `sign-in ${email(n)} failed: ${res.status} ${(await res.text()).slice(0, 200)} ` +
          "(run `create` first; 429 = raise the test project's auth rate limit or --delay-ms)",
      );
    }
    const body = await res.json();
    out.push({ user_id: body.user?.id ?? null, access_token: body.access_token, expires_at: body.expires_at });
    await pause();
  }
  writeFileSync(
    OUT,
    `${JSON.stringify({ project_ref: ref, minted_at: new Date().toISOString(), tokens: out }, null, 1)}\n`,
    { mode: 0o600 },
  );
  chmodSync(OUT, 0o600);
  const soonest = Math.min(...out.map((item) => item.expires_at || Infinity));
  console.log(
    `[provision] project ${ref}: wrote ${out.length} access tokens to ${OUT}; ` +
      `first expiry ${Number.isFinite(soonest) ? new Date(soonest * 1000).toISOString() : "unknown"}`,
  );
}

await (command === "create" ? create() : tokens());
