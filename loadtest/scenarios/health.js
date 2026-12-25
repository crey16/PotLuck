// Unauthenticated baseline: GET /api/health.
//
// What it represents: the floor — routing, the observability middleware, JSON
// serialisation and the network path (Ingress/LB → pod), with no auth and no
// database. If this knee is low, nothing above it can be higher.
//
// What it does not: any user work. `/api/health` without `?db=1` never
// touches Postgres or Supabase Auth, by design (it is the liveness probe,
// deploy/k8s/DESIGN.md §7).
//
// HEALTH_DB=1 switches to `/api/health?db=1`, which does a `SELECT 1` through
// the psycopg pool (max_size=2 per process, api/db.py) — the cheapest way to
// find the pool/pooler ceiling in isolation. It touches the database the API
// is configured with, so only use it when that is the test project.
//
//   k6 run -e BASE_URL=http://localhost:8813 loadtest/scenarios/health.js

import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, buildOptions, describeRun, env, think } from "../lib/config.js";

const WITH_DB = env("HEALTH_DB", "0") === "1";
const PATH = WITH_DB ? "/api/health?db=1" : "/api/health";
const EP = WITH_DB ? "health_db" : "health";

export const options = buildOptions({ exec: "default", primary: EP });

export function setup() {
  console.log(`[loadtest] ${JSON.stringify(describeRun(`health${WITH_DB ? "+db" : ""}`))}`);
  const res = http.get(`${BASE_URL}${PATH}`, { tags: { ep: "preflight" } });
  if (res.status === 0) {
    throw new Error(`cannot reach ${BASE_URL}${PATH}: ${res.error}`);
  }
}

export default function iteration() {
  const res = http.get(`${BASE_URL}${PATH}`, { tags: { ep: EP, name: PATH } });
  check(res, {
    "health 200": (r) => r.status === 200,
    'health status "ok"': (r) => {
      try {
        return r.json("status") === "ok";
      } catch {
        return false;
      }
    },
  });
  think(sleep);
}
