// Bearer tokens for the authenticated scenarios.
//
// The API verifies a Supabase access token against
// `${SUPABASE_URL}/auth/v1/.well-known/jwks.json` (api/deps.py), so a load
// test needs REAL access tokens minted by the SAME Supabase project the API
// under test is configured with. There is no test bypass in the API and there
// must not be one.
//
// Tokens come from, in order:
//   TOKENS_FILE  path to the JSON written by tokens/provision.mjs:
//                { "project_ref": "...", "tokens": [{ "user_id", "access_token", "expires_at" }] }
//   TOKEN        a single access token (smoke runs only — see below)
//
// Never a password. provision.mjs exchanges the test accounts' credentials
// for tokens outside k6; k6 only ever sees short-lived access tokens, and the
// tokens file is git-ignored.
//
// One VU = one account. The drill and play writes take `select ... for
// update` on the caller's profile row, so N VUs sharing one account measure
// row-lock queueing on a single row, not the service. requireTokens() warns
// loudly when the pool is smaller than the peak VU count.

import http from "k6/http";
import exec from "k6/execution";
import { SharedArray } from "k6/data";
import encoding from "k6/encoding";
import { BASE_URL, env, maxVus, totalDurationS } from "./config.js";

const TOKENS_FILE = env("TOKENS_FILE", "");
const SINGLE_TOKEN = env("TOKEN", "");

function loadPool() {
  if (TOKENS_FILE) {
    let parsed;
    try {
      // open() resolves relative to THIS file; pass an absolute path to be safe.
      parsed = JSON.parse(open(TOKENS_FILE));
    } catch (error) {
      throw new Error(
        `[loadtest auth] could not read TOKENS_FILE=${TOKENS_FILE}: ${error}. ` +
          "Pass an absolute path to the file tokens/provision.mjs wrote.",
      );
    }
    const list = Array.isArray(parsed) ? parsed : parsed.tokens;
    if (!Array.isArray(list) || list.length === 0) {
      throw new Error(`[loadtest auth] TOKENS_FILE=${TOKENS_FILE} contains no tokens`);
    }
    return list.map((item, index) => {
      if (!item || typeof item.access_token !== "string" || !item.access_token) {
        throw new Error(`[loadtest auth] TOKENS_FILE entry ${index} has no access_token`);
      }
      return {
        access_token: item.access_token,
        user_id: item.user_id || null,
        expires_at: Number(item.expires_at) || null,
      };
    });
  }
  if (SINGLE_TOKEN) {
    return [{ access_token: SINGLE_TOKEN, user_id: null, expires_at: null }];
  }
  return [];
}

// SharedArray: parsed once, shared read-only across VUs instead of copied
// into each VU's memory.
const POOL = new SharedArray("potluck-tokens", loadPool);

function decodeClaims(token) {
  try {
    const part = token.split(".")[1];
    return JSON.parse(encoding.b64decode(part, "rawurl", "s"));
  } catch {
    return null;
  }
}

/** Token for the current VU: VU n always uses account n (mod pool size). */
export function tokenForVu() {
  // 1-based in VUs; 0 in setup()/teardown(), which use account 1.
  const vu = Math.max(1, exec.vu.idInTest);
  return POOL[(vu - 1) % POOL.length].access_token;
}

export function authHeaders(extra = {}) {
  return Object.assign(
    {
      Authorization: `Bearer ${tokenForVu()}`,
      "Content-Type": "application/json",
    },
    extra,
  );
}

/**
 * Call from setup(). Aborts the whole test — before any load — with a message
 * that says exactly what is wrong, instead of letting every VU spray 401s that
 * would be recorded as an error rate.
 *
 * @param {string} probePath an authenticated GET that does not write, used to
 *                           prove the API accepts these tokens
 */
export function requireTokens(probePath) {
  if (POOL.length === 0) {
    exec.test.abort(
      "[loadtest auth] no tokens. This scenario is authenticated: set TOKENS_FILE " +
        "to the JSON from `node loadtest/tokens/provision.mjs` (accounts on a " +
        "NON-production Supabase project), or TOKEN=<access token> for a smoke run. " +
        "See loadtest/README.md#test-accounts-and-tokens.",
    );
  }

  const peak = maxVus();
  if (POOL.length < peak) {
    console.warn(
      `[loadtest auth] ${POOL.length} token(s) for up to ${peak} VUs: accounts will be ` +
        "shared, and writes lock the shared profile row. Results would measure " +
        "row-lock queueing, not the API. Provision at least as many accounts as the " +
        "peak VU count before recording numbers.",
    );
  }

  const now = Math.floor(Date.now() / 1000);
  const deadline = now + totalDurationS();
  const issuers = {};
  POOL.forEach((item, index) => {
    const claims = decodeClaims(item.access_token);
    if (!claims) {
      exec.test.abort(
        `[loadtest auth] token ${index} is not a JWT. Expected a Supabase access token.`,
      );
    }
    const expires = item.expires_at || claims.exp;
    if (expires && expires < deadline) {
      exec.test.abort(
        `[loadtest auth] token ${index} expires at ${new Date(expires * 1000).toISOString()}, ` +
          `before this run ends (~${totalDurationS()}s from now). Re-run ` +
          "tokens/provision.mjs immediately before the test; Supabase access tokens " +
          "live 1 hour by default.",
      );
    }
    if (claims.iss) issuers[claims.iss] = true;
  });
  const issuerList = Object.keys(issuers);
  console.log(`[loadtest auth] ${POOL.length} token(s), issuer(s): ${issuerList.join(", ") || "?"}`);

  const forbidden = String(env("LOADTEST_FORBID_SUPABASE_REFS", ""))
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  for (const ref of forbidden) {
    if (issuerList.some((iss) => iss.indexOf(`//${ref}.`) >= 0)) {
      exec.test.abort(
        `[loadtest auth] tokens were issued by Supabase project ${ref}, which is listed ` +
          "in LOADTEST_FORBID_SUPABASE_REFS (production). Never load production.",
      );
    }
  }

  // Probe with the first token: proves the API's SUPABASE_URL matches the
  // project that minted the tokens. Tagged so it never lands in a step's
  // submetrics.
  const res = http.get(`${BASE_URL}${probePath}`, {
    headers: { Authorization: `Bearer ${POOL[0].access_token}` },
    tags: { ep: "auth_probe" },
  });
  if (res.status === 401 || res.status === 403) {
    exec.test.abort(
      `[loadtest auth] the API rejected the token (${res.status} on GET ${probePath}: ` +
        `${String(res.body).slice(0, 120)}). The API verifies tokens against its own ` +
        "SUPABASE_URL's JWKS: the tokens must come from that same (non-production) " +
        "project, must not be expired, and the API needs network access to the JWKS " +
        "(locally: SSL_CERT_FILE, see CLAUDE.md M2 traps).",
    );
  }
  if (res.status === 0) {
    exec.test.abort(`[loadtest auth] cannot reach ${BASE_URL}: ${res.error}`);
  }
  if (res.status >= 400) {
    exec.test.abort(
      `[loadtest auth] auth probe GET ${probePath} returned ${res.status}: ` +
        `${String(res.body).slice(0, 200)}. Fix the target before loading it ` +
        "(a 404 'profile not found' means the account has no profiles row; a 5xx " +
        "usually means the API has no DATABASE_URL).",
    );
  }
  return { tokens: POOL.length };
}
