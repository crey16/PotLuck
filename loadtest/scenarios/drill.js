// Drill answer submit: POST /api/progress/attempts.
//
// What it represents: the hottest write in the product. Every answered drill
// question in /drill posts one of these (lib/drill/recordAttempt.ts builds the
// body; AttemptIn in api/index.py validates it). Server-side it is one
// transaction: JWT verification (JWKS, cached per process), `select ... for
// update` on the caller's profile, insert into attempts, upsert skill_stats,
// upsert user_daily_activity, update profiles. That is the realistic shape of
// "a user answering questions".
//
// Each iteration models one question: answer, then THINK_S seconds of reading
// the explanation. Every DRILL_STATE_EVERY-th iteration also reloads drill
// state (GET /api/progress/drill-state — the read /drill does on first paint),
// so the mix is roughly "open a drill, answer a run of questions".
//
// What it does not represent:
//   - Question generation. Drills are generated in the browser
//     (lib/drill/kinds/*); the server only records the result.
//   - The XP/leaderboard fan-out: the browser reads profiles via Supabase
//     REST/Realtime, not through this API.
//   - Correctness. drill_payload is a representative potodds payload; the
//     server stores it opaquely and trusts the client's is_correct (except
//     "unsure", which it forces to wrong).
//
// Side effects on the target project: rows in attempts/skill_stats/
// user_daily_activity and XP on the test accounts. That is why it must be a
// throwaway test project.
//
//   k6 run -e BASE_URL=... -e TOKENS_FILE=/abs/path/tokens.json loadtest/scenarios/drill.js

import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, buildOptions, countInvalid, describeRun, envNumber, think } from "../lib/config.js";
import { authHeaders, requireTokens } from "../lib/auth.js";

// UNSURE ("__unsure__") mirrors lib/drill/contract.ts.
// The non-play kinds AttemptIn accepts. `play` is rejected with 409 by
// design (play is server-graded through /api/play), so it is never sent.
const KINDS = ["outs", "rule24", "potodds", "decision", "implied", "ev", "bluff", "concepts", "preflop", "pushfold"];
const DRILL_STATE_EVERY = envNumber("DRILL_STATE_EVERY", 10);
const UNSURE_SHARE = envNumber("UNSURE_SHARE", 0.05);

export const options = buildOptions({ exec: "default", primary: "attempt" });

export function setup() {
  console.log(`[loadtest] ${JSON.stringify(describeRun("drill"))}`);
  return requireTokens("/api/progress/drill-state");
}

let answered = 0;

function payload(kind) {
  // Shaped like lib/drill/kinds/potodds.ts's payload; same size class as the
  // real ones (a handful of numbers), which is what matters to the server.
  const potBefore = 20 + Math.floor(Math.random() * 180);
  const bet = Math.max(5, Math.round(potBefore * (0.33 + Math.random() * 0.9)));
  return {
    level: 1 + Math.floor(Math.random() * 3),
    oppMode: "single",
    potBefore,
    bet,
    extra: 0,
    pot: potBefore + bet,
    call: bet,
    loadtest: true,
    kind,
  };
}

export default function iteration() {
  if (answered % DRILL_STATE_EVERY === 0) {
    const state = http.get(`${BASE_URL}/api/progress/drill-state`, {
      headers: authHeaders(),
      tags: { ep: "drill_state", name: "/api/progress/drill-state" },
    });
    check(state, { "drill-state 200": (r) => r.status === 200 });
  }
  answered += 1;

  const kind = KINDS[Math.floor(Math.random() * KINDS.length)];
  const unsure = Math.random() < UNSURE_SHARE;
  const body = {
    drill_kind: kind,
    drill_payload: payload(kind),
    answer: unsure ? "__unsure__" : String(Math.floor(Math.random() * 4)),
    is_correct: unsure ? false : Math.random() < 0.6,
    response_type: unsure ? "unsure" : "answer",
  };
  const res = http.post(`${BASE_URL}/api/progress/attempts`, JSON.stringify(body), {
    headers: authHeaders(),
    tags: { ep: "attempt", name: "/api/progress/attempts" },
  });
  check(res, {
    "attempt 200": (r) => r.status === 200,
    "attempt returns profile": (r) => {
      try {
        return typeof r.json("xp") === "number";
      } catch {
        return false;
      }
    },
  });
  if (res.status === 401) {
    countInvalid(res.status, "attempt");
    // Expired mid-run or revoked. Every following request would 401 too.
    console.error("[loadtest auth] 401 mid-run: token expired or revoked; results are invalid");
  }
  think(sleep);
}
