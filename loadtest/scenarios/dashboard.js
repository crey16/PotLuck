// Signed-in read mix — the closest an API load test gets to "dashboard read".
//
// READ THIS BEFORE QUOTING A NUMBER FROM IT. The real home dashboard (`/`) is
// a Next.js server render that reads Supabase directly over REST with the
// user's JWT (lib/drill/serverStats.ts, lib/learn/server.ts,
// lib/placement/server.ts); friends, leaderboards and games read Supabase
// from the browser (lib/social/queries.ts, lib/games/queries.ts, Realtime).
// None of that passes through FastAPI, so none of it is exercised here. A
// load test of those paths loads Supabase's PostgREST and the web tier, and
// needs a different harness (authenticated page loads against `web`, with
// Supabase session cookies) — see README "What an API load test cannot
// represent".
//
// What this DOES represent: the authenticated GETs the browser makes to the
// API when a signed-in player opens the read-heavy pages —
//   GET /api/progress/drill-state   /drill first paint (adaptive difficulty)
//   GET /api/daily                  /daily (creates today's daily row on the
//                                   first call of the ET day; reads after)
//   GET /api/recommendations/next   "what next" (lib/learn/api.ts)
//   GET /api/play/sessions?limit=20 /play/history
//   GET /api/content/version        unauthenticated content-cache check
// one page's worth per iteration, weighted towards drill-state (the most
// frequent page open).
//
//   k6 run -e BASE_URL=... -e TOKENS_FILE=/abs/tokens.json loadtest/scenarios/dashboard.js

import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, buildOptions, describeRun, think } from "../lib/config.js";
import { authHeaders, requireTokens } from "../lib/auth.js";

const PAGES = [
  { weight: 4, ep: "drill_state", path: "/api/progress/drill-state", auth: true },
  { weight: 2, ep: "daily", path: "/api/daily", auth: true },
  { weight: 2, ep: "recommendation", path: "/api/recommendations/next", auth: true },
  { weight: 1, ep: "play_sessions", path: "/api/play/sessions?limit=20", name: "/api/play/sessions", auth: true },
  { weight: 1, ep: "content_version", path: "/api/content/version", auth: false },
];
const TOTAL = PAGES.reduce((sum, page) => sum + page.weight, 0);

export const options = buildOptions({ exec: "default", primary: "drill_state" });

export function setup() {
  console.log(`[loadtest] ${JSON.stringify(describeRun("dashboard"))}`);
  return requireTokens("/api/progress/drill-state");
}

function pick() {
  let roll = Math.random() * TOTAL;
  for (const page of PAGES) {
    roll -= page.weight;
    if (roll < 0) return page;
  }
  return PAGES[0];
}

export default function iteration() {
  const page = pick();
  const res = http.get(`${BASE_URL}${page.path}`, {
    headers: page.auth ? authHeaders() : {},
    tags: { ep: page.ep, name: page.name || page.path },
  });
  check(res, { [`${page.ep} 200`]: (r) => r.status === 200 });
  think(sleep);
}
