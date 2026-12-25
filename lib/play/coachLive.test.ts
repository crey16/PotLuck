import assert from "node:assert/strict";
import test from "node:test";
import {
  COACH_LIVE_COOKIE,
  COACH_RECHECK_MS,
  coachLiveCookieString,
  createLatestOnlyGate,
  liveNoteView,
  maybeRequestLiveNote,
  parseCoachLive,
  readCoachLive,
  shouldRecheckCoach,
  shouldRequestLiveNote,
  toggleVisible,
  writeCoachLive,
  type LiveNote,
  type LiveTarget,
} from "./coachLive";

// --- Task 1: the cookie toggle -------------------------------------------

test("the live-coach cookie has a fixed name", () => {
  assert.equal(COACH_LIVE_COOKIE, "potluck_coach_live");
});

test("parseCoachLive defaults off: only exactly '1' means on", () => {
  assert.equal(parseCoachLive(undefined), false);
  assert.equal(parseCoachLive(""), false);
  assert.equal(parseCoachLive("0"), false);
  assert.equal(parseCoachLive("true"), false);
  assert.equal(parseCoachLive("1"), true);
});

test("readCoachLive finds the cookie in a Cookie header", () => {
  assert.equal(readCoachLive(""), false);
  assert.equal(readCoachLive("a=b; potluck_coach_live=1; c=d"), true);
  assert.equal(readCoachLive("potluck_coach_live=0"), false);
});

test("readCoachLive does not match a lookalike cookie name", () => {
  assert.equal(readCoachLive("xpotluck_coach_live=1"), false);
  assert.equal(readCoachLive("potluck_coach_live_x=1"), false);
});

test("readCoachLive tolerates missing whitespace between cookies", () => {
  assert.equal(readCoachLive("a=b;potluck_coach_live=1"), true);
  assert.equal(readCoachLive("  potluck_coach_live=1  ;a=b"), true);
});

test("coachLiveCookieString keeps the choice for a year, site-wide", () => {
  assert.equal(
    coachLiveCookieString(true),
    "potluck_coach_live=1; path=/; max-age=31536000; samesite=lax",
  );
  assert.equal(
    coachLiveCookieString(false),
    "potluck_coach_live=0; path=/; max-age=31536000; samesite=lax",
  );
});

test("writeCoachLive round-trips through readCoachLive", () => {
  const fake = { cookie: "" };
  writeCoachLive(true, fake);
  assert.equal(fake.cookie, coachLiveCookieString(true));
  assert.equal(readCoachLive(fake.cookie), true);
  writeCoachLive(false, fake);
  assert.equal(readCoachLive(fake.cookie), false);
});

test("writeCoachLive swallows a cookie setter that throws (cookies blocked)", () => {
  const blocked = {
    get cookie() {
      return "";
    },
    set cookie(_v: string) {
      throw new Error("SecurityError: cookies are blocked");
    },
  };
  assert.doesNotThrow(() => writeCoachLive(true, blocked));
});

test("writeCoachLive is a no-op with no target and no document (server/Node)", () => {
  assert.equal((globalThis as { document?: unknown }).document, undefined);
  assert.doesNotThrow(() => writeCoachLive(true));
});

// --- Task 2: the gates ----------------------------------------------------

test("toggleVisible: the toggle shows only once the coach is available", () => {
  assert.equal(toggleVisible("available"), true);
  assert.equal(toggleVisible("checking"), false);
  assert.equal(toggleVisible("hidden"), false);
});

const requestArgs = {
  enabled: true,
  status: "available" as const,
  decisionId: "33333333-3333-4333-8333-333333333333",
  verdict: "correct",
  replaying: false,
};

test("shouldRequestLiveNote: requests when on, available, saved and graded", () => {
  assert.equal(shouldRequestLiveNote(requestArgs), true);
});

test("no request when off", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, enabled: false }), false);
});

test("shouldRequestLiveNote: no request while the status is still checking", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, status: "checking" }), false);
});

test("shouldRequestLiveNote: no request when the coach is hidden", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, status: "hidden" }), false);
});

test("shouldRequestLiveNote: no request without a server decision id", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, decisionId: undefined }), false);
  assert.equal(shouldRequestLiveNote({ ...requestArgs, decisionId: "" }), false);
});

test("shouldRequestLiveNote: no request for an ungraded decision", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, verdict: "ungraded" }), false);
});

test("shouldRequestLiveNote: no request while replaying", () => {
  assert.equal(shouldRequestLiveNote({ ...requestArgs, replaying: true }), false);
});

// --- Task 3: stale-note derivation ------------------------------------------

const note: LiveNote<string> = { clientDecisionId: "c-1", explanation: "Calling is fine." };
const viewArgs = {
  enabled: true,
  status: "available" as const,
  replaying: false,
  latestClientDecisionId: "c-1",
  note,
};

test("liveNoteView: no note, nothing to show", () => {
  assert.equal(liveNoteView({ ...viewArgs, note: null }), null);
});

test("liveNoteView: shows the note while its decision is the latest", () => {
  assert.equal(liveNoteView(viewArgs), "Calling is fine.");
});

test("liveNoteView: a note that arrives after a newer decision is dropped", () => {
  assert.equal(liveNoteView({ ...viewArgs, latestClientDecisionId: "c-2" }), null);
});

test("liveNoteView: a new hand (empty review) drops the note", () => {
  assert.equal(liveNoteView({ ...viewArgs, latestClientDecisionId: undefined }), null);
});

test("liveNoteView: hidden while replaying", () => {
  assert.equal(liveNoteView({ ...viewArgs, replaying: true }), null);
});

test("liveNoteView: hidden when the toggle is off", () => {
  assert.equal(liveNoteView({ ...viewArgs, enabled: false }), null);
});

test("liveNoteView: hidden when the coach is unavailable", () => {
  assert.equal(liveNoteView({ ...viewArgs, status: "hidden" }), null);
  assert.equal(liveNoteView({ ...viewArgs, status: "checking" }), null);
});

// --- Task 4: latest-only gate in front of the serial client ----------------

type Outcome = { kind: string };

/** A fake `explain` whose promises are settled by hand, in call order. */
function fakeExplain() {
  const calls: string[] = [];
  const settlers: { resolve: (o: Outcome) => void; reject: (e: unknown) => void }[] = [];
  const explain = (decisionId: string) => {
    calls.push(decisionId);
    return new Promise<Outcome>((resolve, reject) => {
      settlers.push({ resolve, reject });
    });
  };
  return { calls, settlers, explain };
}

/** Let the gate's `.then` callbacks run. */
const flush = () => new Promise<void>((r) => setImmediate(r));

const target = (id: string): LiveTarget => ({ clientDecisionId: `c-${id}`, decisionId: `d-${id}` });

test("gate: an idle request is sent straight away", () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  gate.request(target("A"), () => {});
  assert.deepEqual(f.calls, ["d-A"]);
});

test("gate: while busy only the newest request waits; older pending ones are never sent", async () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  const results: string[] = [];
  const onResult = (t: LiveTarget, o: Outcome) => results.push(`${t.decisionId}:${o.kind}`);
  gate.request(target("A"), onResult);
  gate.request(target("B"), onResult);
  gate.request(target("C"), onResult);
  assert.deepEqual(f.calls, ["d-A"]);

  f.settlers[0].resolve({ kind: "ok" });
  await flush();
  assert.deepEqual(results, ["d-A:ok"]);
  assert.deepEqual(f.calls, ["d-A", "d-C"]);

  f.settlers[1].resolve({ kind: "ok" });
  await flush();
  assert.deepEqual(results, ["d-A:ok", "d-C:ok"]);
  assert.deepEqual(f.calls, ["d-A", "d-C"], "B is never sent");
});

test("gate: cancelPending drops the waiting request but the in-flight result still arrives", async () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  const results: string[] = [];
  const onResult = (t: LiveTarget) => results.push(t.decisionId);
  gate.request(target("A"), onResult);
  gate.request(target("B"), onResult);
  gate.cancelPending();

  f.settlers[0].resolve({ kind: "ok" });
  await flush();
  assert.deepEqual(results, ["d-A"]);
  assert.deepEqual(f.calls, ["d-A"]);
});

test("gate: an unavailable answer drops the pending request", async () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  const results: string[] = [];
  const onResult = (t: LiveTarget, o: Outcome) => results.push(`${t.decisionId}:${o.kind}`);
  gate.request(target("A"), onResult);
  gate.request(target("B"), onResult);

  f.settlers[0].resolve({ kind: "unavailable" });
  await flush();
  assert.deepEqual(results, ["d-A:unavailable"]);
  assert.deepEqual(f.calls, ["d-A"]);
});

test("gate: a rejecting explain does not wedge the gate", async () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  const results: string[] = [];
  gate.request(target("A"), (t) => results.push(t.decisionId));

  f.settlers[0].reject(new Error("network blew up"));
  await flush();
  assert.equal(results.length, 0, "a rejection has no outcome to report");

  gate.request(target("B"), (t) => results.push(t.decisionId));
  assert.deepEqual(f.calls, ["d-A", "d-B"]);
});

test("gate: a rejection still sends the pending request", async () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  gate.request(target("A"), () => {});
  gate.request(target("B"), () => {});

  f.settlers[0].reject(new Error("boom"));
  await flush();
  assert.deepEqual(f.calls, ["d-A", "d-B"]);
});

test("no request when off: maybeRequestLiveNote never reaches explain", () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  maybeRequestLiveNote(gate, { ...requestArgs, enabled: false }, target("A"), () => {});
  assert.equal(f.calls.length, 0);
});

test("maybeRequestLiveNote forwards to the gate when the request is allowed", () => {
  const f = fakeExplain();
  const gate = createLatestOnlyGate(f.explain);
  maybeRequestLiveNote(gate, requestArgs, target("A"), () => {});
  assert.deepEqual(f.calls, ["d-A"]);
});

// --- Recovery: no permanent dead state after a transient 503 ----------------

test("shouldRecheckCoach: never while the coach was not lost mid-session", () => {
  assert.equal(shouldRecheckCoach(null, 1_000_000), false);
});

test("shouldRecheckCoach: not straight after losing it (no status call per hand)", () => {
  assert.equal(shouldRecheckCoach(1_000_000, 1_000_000 + COACH_RECHECK_MS - 1), false);
});

test("shouldRecheckCoach: once the back-off has passed, check again", () => {
  assert.equal(shouldRecheckCoach(1_000_000, 1_000_000 + COACH_RECHECK_MS), true);
});

test("the recheck back-off is long enough not to hammer status, short enough to recover", () => {
  assert.ok(COACH_RECHECK_MS >= 10_000 && COACH_RECHECK_MS <= 120_000);
});
