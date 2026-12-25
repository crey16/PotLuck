// /play decision flow: session → hand → decisions → complete.
//
// What it represents: a signed-in player playing BTN-vs-BB hands on /play,
// through the same endpoints lib/play/api.ts calls, in the same order:
//
//   POST  /api/play/sessions                       once per HANDS_PER_SESSION hands
//   POST  /api/play/sessions/{id}/hands            deal a scripted hand
//   POST  /api/play/hands/{id}/decisions     ×~4   the measured request ("decision")
//   PATCH /api/play/hands/{id}  {completed}        record the finished hand
//   PATCH /api/play/sessions/{id} {completed}      close the session
//
// It is STATEFUL: a decision is only accepted if it is the next node on the
// hand's solve branch (api/play_solver.py::next_node_or_end), otherwise 409.
// The browser knows the branch from the pack it downloads; this script uses
// loadtest/fixtures/play-hands.json, built from the same pack by
// fixtures/build-play-fixture.mjs and validated against the server's own walk.
//
// The decision is the heaviest write in the API: profile lock, session and
// hand locks (in that global order), pack lookup + grading in Python, an
// attempts row, skill_stats, daily activity, XP, the decision row and one
// row per available action. api/play_solver.py caches parsed solve files
// per process, sized to hold the whole pack (#45). The default fixture
// (6 flops) is the warm-cache control; PLAY_FIXTURE=../fixtures/play-hands-25.json
// spreads hands over all 25 flops, the realistic load. run.sh records which
// one a run used (summary.meta.json `play_fixture`, shown in the report).
//
// What it does not represent:
//   - Downloading the solve pack (static files from the web tier / CDN).
//   - Rendering, chip animation, the review screen's reads (GET /api/play/hands/{id}
//     is called by /play/history, not per decision).
//   - Replays ("Play From Here"): unscored and never sent to the server.
//   - Hands that end in a stopping point other than "river": sessions here use
//     the default config, so every hand plays to its terminal node.
//
//   node loadtest/fixtures/build-play-fixture.mjs   # once per pack change
//   k6 run -e BASE_URL=... -e TOKENS_FILE=/abs/tokens.json loadtest/scenarios/play.js

import http from "k6/http";
import exec from "k6/execution";
import { check, sleep } from "k6";
import { SharedArray } from "k6/data";
import { BASE_URL, buildOptions, countInvalid, describeRun, env, envNumber, think } from "../lib/config.js";
import { authHeaders, requireTokens } from "../lib/auth.js";

const FIXTURE_PATH = env("PLAY_FIXTURE", "../fixtures/play-hands.json");
const HANDS_PER_SESSION = envNumber("HANDS_PER_SESSION", 10);

const FIXTURE = new SharedArray("play-fixture", () => {
  const parsed = JSON.parse(open(FIXTURE_PATH));
  return [{ content_hash: parsed.content_hash, solve_pack_id: parsed.solve_pack_id }];
});
const HANDS = new SharedArray("play-hands", () => JSON.parse(open(FIXTURE_PATH)).hands);

export const options = buildOptions({ exec: "default", primary: "decision" });

export function setup() {
  console.log(`[loadtest] ${JSON.stringify(describeRun("play"))}`);
  const auth = requireTokens("/api/play/pack");
  const res = http.get(`${BASE_URL}/api/play/pack`, {
    headers: authHeaders(),
    tags: { ep: "preflight" },
  });
  const pack = res.status === 200 ? res.json() : null;
  if (!pack || pack.verified !== true) {
    exec.test.abort(
      `[loadtest play] the API cannot read its solve pack (GET /api/play/pack → ${res.status}: ` +
        `${String(res.body).slice(0, 200)}). Every decision would 503.`,
    );
  }
  if (pack.content_hash !== FIXTURE[0].content_hash) {
    exec.test.abort(
      `[loadtest play] fixture was built for pack ${FIXTURE[0].content_hash}, the API serves ` +
        `${pack.content_hash}. Rebuild: node loadtest/fixtures/build-play-fixture.mjs`,
    );
  }
  return auth;
}

function uuid() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  // RFC 4122 v4 fallback.
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

// Per-VU state (each VU is its own JS runtime).
let sessionId = null;
let handsInSession = 0;

function post(path, body, ep, name) {
  return http.post(`${BASE_URL}${path}`, JSON.stringify(body), {
    headers: authHeaders(),
    tags: { ep, name },
  });
}

function patch(path, body, ep, name) {
  return http.patch(`${BASE_URL}${path}`, JSON.stringify(body), {
    headers: authHeaders(),
    tags: { ep, name },
  });
}

function json(res, key) {
  try {
    return res.json(key);
  } catch {
    return undefined;
  }
}

export default function iteration() {
  if (sessionId === null) {
    const res = post("/api/play/sessions", { client_session_id: uuid() }, "session_create", "/api/play/sessions");
    if (!check(res, { "session 201": (r) => r.status === 201 })) {
      // Nothing below can succeed without a session; back off rather than
      // turning one failure into a burst of 404s.
      think(sleep);
      return;
    }
    sessionId = json(res, "id");
    handsInSession = 0;
  }

  const hand = HANDS[Math.floor(Math.random() * HANDS.length)];
  const created = post(
    `/api/play/sessions/${sessionId}/hands`,
    { client_hand_id: uuid(), source_hand_id: hand.source_hand_id },
    "hand_create",
    "/api/play/sessions/{session_id}/hands",
  );
  if (!check(created, { "hand 201": (r) => r.status === 201 })) {
    sessionId = null; // start clean next iteration
    think(sleep);
    return;
  }
  const handId = json(created, "id");

  for (const step of hand.steps) {
    think(sleep); // the player reads the table
    const res = post(
      `/api/play/hands/${handId}/decisions`,
      { client_decision_id: uuid(), node_path: step.node_path, chosen_action_code: step.action },
      "decision",
      "/api/play/hands/{hand_id}/decisions",
    );
    const ok = check(res, {
      "decision 201": (r) => r.status === 201,
      "decision graded": (r) => typeof json(r, "verdict") === "string",
    });
    if (!ok) {
      countInvalid(res.status, "decision"); // 401 (token) or 409 (fixture) invalidate the run
      if (res.status === 409) {
        console.error(
          `[loadtest play] 409 on ${hand.source_hand_id} at ${step.node_path}: the fixture ` +
            "no longer matches the server's solve branch — rebuild it",
        );
      }
      patch(`/api/play/hands/${handId}`, { status: "abandoned" }, "hand_abandon", "/api/play/hands/{hand_id}");
      return;
    }
  }

  const done = patch(`/api/play/hands/${handId}`, { status: "completed" }, "hand_complete", "/api/play/hands/{hand_id}");
  check(done, { "hand completed": (r) => r.status === 200 && json(r, "status") === "completed" });

  handsInSession += 1;
  if (handsInSession >= HANDS_PER_SESSION) {
    const closed = patch(
      `/api/play/sessions/${sessionId}`,
      { status: "completed" },
      "session_complete",
      "/api/play/sessions/{session_id}",
    );
    check(closed, { "session completed": (r) => r.status === 200 });
    sessionId = null;
  }
}
