import test from "node:test";
import assert from "node:assert/strict";
import {
  coachRowView,
  createCoachClient,
  explanationLabel,
  type CoachClientDeps,
  type ExplainRowState,
} from "./coach";

/* ------------------------------------------------------------------ *
 * Task 1 — the label a player sees next to an explanation
 * ------------------------------------------------------------------ */

test("label: model text (llm) is labelled AI-written", () => {
  assert.deepEqual(explanationLabel({ source: "llm", ai: true }), {
    text: "AI-written",
    isAi: true,
  });
});

test("label: retried model text (llm_retry) is labelled AI-written", () => {
  assert.deepEqual(explanationLabel({ source: "llm_retry", ai: true }), {
    text: "AI-written",
    isAi: true,
  });
});

test("label: the template is a Summary and never mentions AI", () => {
  const label = explanationLabel({ source: "template", ai: false });
  assert.deepEqual(label, { text: "Summary", isAi: false });
  assert.doesNotMatch(label.text, /AI/);
});

test("label: an inconsistent template with ai:true errs toward AI-written", () => {
  // Never present model text as non-AI: if either signal says AI, it is AI.
  assert.deepEqual(explanationLabel({ source: "template", ai: true }), {
    text: "AI-written",
    isAi: true,
  });
});

/* ------------------------------------------------------------------ *
 * Task 2 — POST /api/coach/explain, with fetch and the token injected
 * ------------------------------------------------------------------ */

const DECISION = "0b9a3f0e-6a55-4c1e-9d1e-1f2a3b4c5d6e";

interface Call {
  url: string;
  init: RequestInit;
}

/** A fake fetch that records every call and answers with `respond`. */
function fakeFetch(respond: (call: Call) => Response | Promise<Response>) {
  const calls: Call[] = [];
  const fetch = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const call = { url: String(input), init };
    calls.push(call);
    return respond(call);
  }) as typeof globalThis.fetch;
  return { fetch, calls };
}

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const client = (fetch: typeof globalThis.fetch, over: Partial<CoachClientDeps> = {}) =>
  createCoachClient({ fetch, getAccessToken: async () => "tok-123", ...over });

const OK_LLM = { text: "Checking keeps your range wide here.", source: "llm", ai: true, cached: false };

test("explain: POSTs exactly {decision_id, mode} with a bearer token", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, OK_LLM));
  await client(fetch).explain(DECISION, "review");
  assert.equal(calls.length, 1);
  const [{ url, init }] = calls;
  assert.equal(url, "/api/coach/explain");
  assert.equal(init.method, "POST");
  const headers = new Headers(init.headers);
  assert.equal(headers.get("Authorization"), "Bearer tok-123");
  assert.equal(headers.get("Content-Type"), "application/json");
  assert.deepEqual(JSON.parse(String(init.body)), { decision_id: DECISION, mode: "review" });
});

test("explain: a 200 llm body is ok and AI", async () => {
  const { fetch } = fakeFetch(() => json(200, OK_LLM));
  assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "ok", ...OK_LLM });
});

test("explain: a 200 template body is ok and not AI", async () => {
  const body = { text: "You checked; best was check.", source: "template", ai: false, cached: true };
  const { fetch } = fakeFetch(() => json(200, body));
  assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "ok", ...body });
});

test("explain: a 503 coach_unavailable is unavailable", async () => {
  const { fetch } = fakeFetch(() => json(503, { reason: "coach_unavailable" }));
  assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "unavailable" });
});

test("explain: a 503 with a non-JSON body is still unavailable", async () => {
  const { fetch } = fakeFetch(() => new Response("Service Unavailable", { status: 503 }));
  assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "unavailable" });
});

test("explain: a 404 is not_found whatever its detail says", async () => {
  for (const detail of ["play decision not found", "something else entirely"]) {
    const { fetch } = fakeFetch(() => json(404, { detail }));
    assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "not_found" });
  }
});

test("explain: a 401 is unavailable", async () => {
  const { fetch } = fakeFetch(() => json(401, { detail: "invalid token" }));
  assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "unavailable" });
});

test("explain: no session is unavailable and never calls fetch", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, OK_LLM));
  const out = await client(fetch, { getAccessToken: async () => null }).explain(DECISION, "review");
  assert.deepEqual(out, { kind: "unavailable" });
  assert.equal(calls.length, 0);
});

test("explain: a 422 or a 500 is failed", async () => {
  for (const status of [422, 500]) {
    const { fetch } = fakeFetch(() => json(status, { detail: [] }));
    assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "failed" });
  }
});

test("explain: a network error or an abort is failed, never thrown", async () => {
  const errors = [
    new TypeError("fetch failed"),
    new DOMException("aborted", "AbortError"),
    new DOMException("timed out", "TimeoutError"),
  ];
  for (const err of errors) {
    const fetch = (async () => {
      throw err;
    }) as typeof globalThis.fetch;
    assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "failed" });
  }
});

test("explain: a token lookup that throws is unavailable, never thrown", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, OK_LLM));
  const out = await client(fetch, {
    getAccessToken: async () => {
      throw new Error("supabase exploded");
    },
  }).explain(DECISION, "review");
  assert.deepEqual(out, { kind: "unavailable" });
  assert.equal(calls.length, 0);
});

test("explain: a malformed 200 is failed", async () => {
  const bodies: Array<Response> = [
    new Response("<html>not json</html>", { status: 200 }),
    json(200, { source: "llm", ai: true, cached: false }),
    json(200, { ...OK_LLM, text: 42 }),
    json(200, { ...OK_LLM, text: "   " }),
    json(200, { ...OK_LLM, source: "gpt" }),
    json(200, { ...OK_LLM, ai: "yes" }),
    json(200, null),
    json(200, ["a"]),
  ];
  for (const body of bodies) {
    const { fetch } = fakeFetch(() => body);
    assert.deepEqual(await client(fetch).explain(DECISION, "review"), { kind: "failed" });
  }
});

test("explain: the request carries an abort signal and times out as failed", async () => {
  let sawSignal = false;
  const fetch = ((_input: RequestInfo | URL, init: RequestInit = {}) =>
    new Promise<Response>((_resolve, reject) => {
      const signal = init.signal;
      sawSignal = signal instanceof AbortSignal;
      signal?.addEventListener("abort", () => reject(signal.reason));
    })) as typeof globalThis.fetch;
  const out = await client(fetch, { timeoutMs: 20 }).explain(DECISION, "review");
  assert.equal(sawSignal, true);
  assert.deepEqual(out, { kind: "failed" });
});

/* ------------------------------------------------------------------ *
 * Task 3 — GET /api/coach/status
 * ------------------------------------------------------------------ */

test("status: GETs /api/coach/status with a bearer token and no body", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, { available: true }));
  assert.equal(await client(fetch).status(), true);
  assert.equal(calls.length, 1);
  const [{ url, init }] = calls;
  assert.equal(url, "/api/coach/status");
  assert.equal(init.method ?? "GET", "GET");
  assert.equal(init.body, undefined);
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer tok-123");
});

test("status: available:false is false", async () => {
  const { fetch } = fakeFetch(() => json(200, { available: false }));
  assert.equal(await client(fetch).status(), false);
});

test("status: every failure is false, never thrown", async () => {
  const responders: Array<() => Response> = [
    () => json(401, { detail: "missing bearer token" }),
    () => json(500, {}),
    () => new Response("nope", { status: 200 }),
    () => json(200, { available: "yes" }),
    () => json(200, null),
    () => {
      throw new TypeError("fetch failed");
    },
  ];
  for (const respond of responders) {
    const { fetch } = fakeFetch(respond);
    assert.equal(await client(fetch).status(), false);
  }
});

test("status: no session is false and never calls fetch", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, { available: true }));
  assert.equal(await client(fetch, { getAccessToken: async () => null }).status(), false);
  assert.equal(calls.length, 0);
});

/* ------------------------------------------------------------------ *
 * Task 4 — one request at a time, the unavailable latch, the memo
 * ------------------------------------------------------------------ */

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

/** Lets every pending microtask and the token lookup run. */
const settle = () => new Promise((r) => setTimeout(r, 0));

const OTHER = "11111111-2222-4333-8444-555555555555";

test("queue: a second explain waits until the first response resolves", async () => {
  const first = deferred<Response>();
  const { fetch, calls } = fakeFetch((call) =>
    JSON.parse(String(call.init.body)).decision_id === DECISION ? first.promise : json(200, OK_LLM)
  );
  const c = client(fetch);
  const a = c.explain(DECISION, "review");
  const b = c.explain(OTHER, "review");
  await settle();
  assert.equal(calls.length, 1, "the second request must not start while the first is in flight");
  first.resolve(json(200, OK_LLM));
  await a;
  await b;
  assert.equal(calls.length, 2);
  assert.equal(JSON.parse(String(calls[1].init.body)).decision_id, OTHER);
});

test("queue: a failed first request does not block the next one", async () => {
  let n = 0;
  const { fetch, calls } = fakeFetch(() => (n++ === 0 ? json(500, {}) : json(200, OK_LLM)));
  const c = client(fetch);
  const [a, b] = await Promise.all([c.explain(DECISION, "review"), c.explain(OTHER, "review")]);
  assert.equal(a.kind, "failed");
  assert.equal(b.kind, "ok");
  assert.equal(calls.length, 2);
});

test("latch: after unavailable, queued and later calls skip the network", async () => {
  const first = deferred<Response>();
  const { fetch, calls } = fakeFetch(() => first.promise);
  const c = client(fetch);
  assert.equal(c.isUnavailable(), false);
  const a = c.explain(DECISION, "review");
  const b = c.explain(OTHER, "review");
  await settle();
  first.resolve(json(503, { reason: "coach_unavailable" }));
  assert.deepEqual(await a, { kind: "unavailable" });
  assert.deepEqual(await b, { kind: "unavailable" });
  assert.deepEqual(await c.explain(OTHER, "live"), { kind: "unavailable" });
  assert.equal(calls.length, 1);
  assert.equal(c.isUnavailable(), true);
});

test("latch: status() returning false does not set the latch", async () => {
  const { fetch } = fakeFetch((call) =>
    call.url.endsWith("/status") ? json(200, { available: false }) : json(200, OK_LLM)
  );
  const c = client(fetch);
  assert.equal(await c.status(), false);
  assert.equal(c.isUnavailable(), false);
});

test("memo: an ok result is reused per (decision, mode) with no new fetch", async () => {
  const { fetch, calls } = fakeFetch(() => json(200, OK_LLM));
  const c = client(fetch);
  const first = await c.explain(DECISION, "review");
  const second = await c.explain(DECISION, "review");
  assert.deepEqual(second, first);
  assert.equal(calls.length, 1);
  await c.explain(DECISION, "live");
  assert.equal(calls.length, 2, "a different mode is a different explanation");
});

test("memo: failed and not_found are not memoized, so Try again refetches", async () => {
  for (const status of [500, 404]) {
    const { fetch, calls } = fakeFetch(() => json(status, {}));
    const c = client(fetch);
    await c.explain(DECISION, "review");
    await c.explain(DECISION, "review");
    assert.equal(calls.length, 2);
  }
});

/* ------------------------------------------------------------------ *
 * Task 5 — which coach state one decision shows
 * ------------------------------------------------------------------ */

const SAVED = { decisionId: DECISION, verdict: "inaccuracy" as const };
const EXPLANATION = { text: "x", source: "llm" as const, ai: true, cached: false };
const ROWS: Array<[ExplainRowState | undefined, string]> = [
  [undefined, "idle"],
  [{ kind: "loading" }, "loading"],
  [{ kind: "ok", explanation: EXPLANATION }, "ok"],
  [{ kind: "not_found" }, "not_found"],
  [{ kind: "failed" }, "failed"],
];

test("row view: nothing shows while the status check runs or once it is hidden", () => {
  for (const status of ["checking", "hidden"] as const) {
    for (const [row] of ROWS) {
      assert.equal(coachRowView(status, row, SAVED), "hidden");
    }
  }
});

test("row view: a decision with no server id (the live summary) is hidden", () => {
  assert.equal(coachRowView("available", undefined, { verdict: "blunder" }), "hidden");
});

test("row view: an ungraded decision is hidden", () => {
  assert.equal(
    coachRowView("available", undefined, { decisionId: DECISION, verdict: "ungraded" }),
    "hidden"
  );
});

test("row view: otherwise the row state decides", () => {
  for (const [row, view] of ROWS) {
    assert.equal(coachRowView("available", row, SAVED), view);
  }
});

test("status: overlapping calls share one request (StrictMode runs effects twice)", async () => {
  const gate = deferred<Response>();
  const { fetch, calls } = fakeFetch(() => gate.promise);
  const c = client(fetch);
  const a = c.status();
  const b = c.status();
  await settle();
  gate.resolve(json(200, { available: true }));
  assert.deepEqual(await Promise.all([a, b]), [true, true]);
  assert.equal(calls.length, 1);
});

test("status: a later call asks again, so the engine coming up is seen", async () => {
  let available = false;
  const { fetch, calls } = fakeFetch(() => json(200, { available }));
  const c = client(fetch);
  assert.equal(await c.status(), false);
  available = true;
  assert.equal(await c.status(), true);
  assert.equal(calls.length, 2);
});

/* ------------------------------------------------------------------ *
 * PR #72 M1 — the latch must not outlive a recovered engine
 * ------------------------------------------------------------------ */

test("latch: 503, then status true on a new mount, then explain sends a request", async () => {
  // The exact repro: the module-level client survives client-side navigation.
  let engineUp = false;
  const { fetch, calls } = fakeFetch((call) => {
    if (call.url.endsWith("/status")) return json(200, { available: engineUp });
    return engineUp ? json(200, OK_LLM) : json(503, { reason: "coach_unavailable" });
  });
  const c = client(fetch);

  // Hand A: the explain gets a 503 and the latch closes.
  assert.equal(await c.status(), false);
  assert.deepEqual(await c.explain(DECISION, "review"), { kind: "unavailable" });
  assert.equal(c.isUnavailable(), true);

  // The engine recovers; hand B mounts and checks status.
  engineUp = true;
  assert.equal(await c.status(), true);
  assert.equal(c.isUnavailable(), false, "a positive status check reopens the latch");

  const before = calls.filter((x) => x.url.endsWith("/explain")).length;
  assert.equal((await c.explain(OTHER, "review")).kind, "ok");
  assert.equal(calls.filter((x) => x.url.endsWith("/explain")).length, before + 1);
});

test("latch: a negative status check leaves a closed latch closed", async () => {
  const { fetch } = fakeFetch((call) =>
    call.url.endsWith("/status")
      ? json(200, { available: false })
      : json(503, { reason: "coach_unavailable" })
  );
  const c = client(fetch);
  await c.explain(DECISION, "review");
  assert.equal(await c.status(), false);
  assert.equal(c.isUnavailable(), true);
});
