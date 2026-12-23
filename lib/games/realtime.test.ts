// Live session sync (#15): the pure parts — which changes we listen to, how a
// burst of them collapses into one reload, and what the connection indicator
// says. The Supabase socket itself is not under test; these rules are the
// places a wrong answer would look fine in a demo and fail at a real table
// (two reloads racing, a burst that never settles, a filter built from an
// unchecked id).

import test from "node:test";
import assert from "node:assert/strict";
import {
  INITIAL_LIVE_STATE,
  LIVE_DEBOUNCE_MS,
  LIVE_GIVE_UP_AFTER,
  LIVE_MAX_WAIT_MS,
  createCoalescer,
  liveBindings,
  liveChannelName,
  liveIndicator,
  nextLiveState,
  type LiveSignal,
  type LiveState,
} from "./realtime";

const SID = "8f14e45f-ceea-467a-9c3b-2b1f5e7a9d10";

// ---------------------------------------------------------------------------
// Channel config
// ---------------------------------------------------------------------------

test("channel name is per session", () => {
  assert.equal(liveChannelName(SID), `games-session-${SID}`);
  assert.notEqual(
    liveChannelName(SID),
    liveChannelName("00000000-0000-4000-8000-000000000000")
  );
});

test("bindings cover every table a live session writes, filtered to this session", () => {
  const b = liveBindings(SID);
  const tables = new Set(b.map((x) => x.table));
  assert.deepEqual(
    [...tables].sort(),
    ["game_sessions", "session_entries", "session_players", "session_settlements"]
  );
  for (const x of b) {
    assert.equal(x.schema, "public");
    const col = x.table === "game_sessions" ? "id" : "session_id";
    assert.equal(x.filter, `${col}=eq.${SID}`, `${x.table} ${x.event}`);
  }
});

test("bindings never subscribe to DELETE (unfilterable, and carries only a primary key)", () => {
  for (const x of liveBindings(SID)) {
    assert.ok(x.event === "INSERT" || x.event === "UPDATE", `${x.table} ${x.event}`);
  }
  // The one delete path (reopen deletes settlements) also UPDATEs the session
  // row, so listening to game_sessions UPDATE is what catches it.
  assert.ok(liveBindings(SID).some((x) => x.table === "game_sessions" && x.event === "UPDATE"));
});

test("entries: both a new entry and a void are heard", () => {
  const events = liveBindings(SID)
    .filter((x) => x.table === "session_entries")
    .map((x) => x.event)
    .sort();
  assert.deepEqual(events, ["INSERT", "UPDATE"]);
});

test("a non-uuid session id is refused rather than spliced into a filter", () => {
  for (const bad of ["", "abc", `${SID},id=neq.0`, `${SID} `, "1 or 1=1"]) {
    assert.throws(() => liveBindings(bad), /session id/i, JSON.stringify(bad));
    assert.throws(() => liveChannelName(bad), /session id/i, JSON.stringify(bad));
  }
  // Case-insensitive uuids are fine.
  assert.doesNotThrow(() => liveBindings(SID.toUpperCase()));
});

// ---------------------------------------------------------------------------
// Connection state machine
// ---------------------------------------------------------------------------

function run(signals: LiveSignal[], from: LiveState = INITIAL_LIVE_STATE) {
  let state = from;
  const resyncs: boolean[] = [];
  for (const s of signals) {
    const r = nextLiveState(state, s);
    state = r.state;
    resyncs.push(r.resync);
  }
  return { state, resyncs };
}

test("starts connecting and hidden", () => {
  assert.equal(INITIAL_LIVE_STATE.status, "connecting");
  assert.equal(liveIndicator("connecting"), null);
});

test("first SUBSCRIBED goes live without a resync (the page just loaded)", () => {
  const { state, resyncs } = run(["SUBSCRIBED"]);
  assert.equal(state.status, "live");
  assert.deepEqual(resyncs, [false]);
});

test("a drop after connecting shows reconnecting; recovery resyncs exactly once", () => {
  const { state, resyncs } = run(["SUBSCRIBED", "CHANNEL_ERROR", "SUBSCRIBED", "SUBSCRIBED"]);
  assert.equal(state.status, "live");
  assert.equal(state.failures, 0);
  // Changes made while the socket was down were never delivered: refetch on
  // recovery, but not again on a redundant SUBSCRIBED.
  assert.deepEqual(resyncs, [false, false, true, false]);
});

test("TIMED_OUT is treated like an error", () => {
  const { state } = run(["SUBSCRIBED", "TIMED_OUT"]);
  assert.equal(state.status, "reconnecting");
});

test("errors before ever connecting stay hidden, then go off", () => {
  // e.g. the migration has not run and the table is not in the publication:
  // the page must look exactly as it did before this feature.
  const signals: LiveSignal[] = Array(LIVE_GIVE_UP_AFTER).fill("CHANNEL_ERROR");
  const partial = run(signals.slice(0, -1));
  assert.equal(partial.state.status, "connecting");
  const full = run(signals);
  assert.equal(full.state.status, "off");
  assert.equal(liveIndicator(full.state.status), null);
});

test("repeated failures while reconnecting give up quietly (hidden, not an error)", () => {
  const signals: LiveSignal[] = ["SUBSCRIBED", ...Array(LIVE_GIVE_UP_AFTER).fill("CHANNEL_ERROR")];
  const { state } = run(signals);
  assert.equal(state.status, "off");
});

test("off is not terminal: a later SUBSCRIBED comes back live and resyncs", () => {
  const signals: LiveSignal[] = [
    "SUBSCRIBED",
    ...Array(LIVE_GIVE_UP_AFTER).fill("CHANNEL_ERROR"),
    "SUBSCRIBED",
  ];
  const { state, resyncs } = run(signals);
  assert.equal(state.status, "live");
  assert.equal(resyncs.at(-1), true);
});

test("first-ever SUBSCRIBED after early errors does not resync", () => {
  const { state, resyncs } = run(["CHANNEL_ERROR", "SUBSCRIBED"]);
  assert.equal(state.status, "live");
  assert.deepEqual(resyncs, [false, false]);
});

test("CLOSED hides the indicator", () => {
  assert.equal(run(["SUBSCRIBED", "CLOSED"]).state.status, "off");
});

test("the indicator only ever speaks for live and reconnecting", () => {
  assert.deepEqual(liveIndicator("live"), { label: "Live", tone: "live" });
  assert.deepEqual(liveIndicator("reconnecting"), {
    label: "Reconnecting…",
    tone: "reconnecting",
  });
  assert.equal(liveIndicator("off"), null);
  assert.equal(liveIndicator("connecting"), null);
});

// ---------------------------------------------------------------------------
// Coalescer — trailing debounce, max wait, single flight
// ---------------------------------------------------------------------------

/** A virtual clock: timers fire only when the test advances time. */
function fakeClock() {
  let now = 0;
  let nextId = 1;
  const timers = new Map<number, { at: number; fn: () => void }>();
  return {
    now: () => now,
    setTimer: (fn: () => void, ms: number) => {
      const id = nextId++;
      timers.set(id, { at: now + ms, fn });
      return id;
    },
    clearTimer: (id: unknown) => {
      timers.delete(id as number);
    },
    async advance(ms: number) {
      const until = now + ms;
      for (;;) {
        let due: [number, { at: number; fn: () => void }] | null = null;
        for (const t of timers) if (t[1].at <= until && (!due || t[1].at < due[1].at)) due = t;
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].fn();
        await flushMicrotasks();
      }
      now = until;
      await flushMicrotasks();
    },
    pending: () => timers.size,
  };
}

async function flushMicrotasks() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

/** A run whose completion the test controls. */
function controlledRun() {
  let calls = 0;
  const resolvers: Array<() => void> = [];
  return {
    fn: () => {
      calls++;
      return new Promise<void>((r) => resolvers.push(r));
    },
    calls: () => calls,
    finish: async () => {
      resolvers.shift()?.();
      await flushMicrotasks();
    },
  };
}

function make(runFn: () => Promise<void>, clock: ReturnType<typeof fakeClock>) {
  return createCoalescer(runFn, {
    delayMs: LIVE_DEBOUNCE_MS,
    maxWaitMs: LIVE_MAX_WAIT_MS,
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
  });
}

test("defaults: 300ms trailing, bounded wait", () => {
  assert.equal(LIVE_DEBOUNCE_MS, 300);
  assert.ok(LIVE_MAX_WAIT_MS > LIVE_DEBOUNCE_MS);
});

test("one event → one run, after the debounce", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS - 1);
  assert.equal(r.calls(), 0);
  await clock.advance(1);
  assert.equal(r.calls(), 1);
});

test("a burst inside the window collapses into one run", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  // Settling a 6-player night inserts a handful of settlement rows and
  // updates the session in one transaction: many events, one reload.
  for (let i = 0; i < 8; i++) {
    c.trigger();
    await clock.advance(50);
  }
  assert.equal(r.calls(), 0);
  await clock.advance(LIVE_DEBOUNCE_MS);
  assert.equal(r.calls(), 1);
});

test("a never-ending trickle still reloads by the max wait", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  for (let t = 0; t < LIVE_MAX_WAIT_MS + 500; t += 100) {
    c.trigger();
    await clock.advance(100);
    if (r.calls() > 0) break;
  }
  assert.equal(r.calls(), 1);
  assert.ok(clock.now() <= LIVE_MAX_WAIT_MS + 100, `ran at ${clock.now()}`);
});

test("never two runs in flight: events during a run queue exactly one more", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  assert.equal(r.calls(), 1);
  // Three more changes land while the first reload is still fetching.
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  assert.equal(r.calls(), 1, "a second reload must not race the first");
  await r.finish();
  // The rerun starts after the first one finishes, so its data is newest.
  assert.equal(r.calls(), 2);
  await r.finish();
  await clock.advance(LIVE_MAX_WAIT_MS * 2);
  assert.equal(r.calls(), 2);
});

test("an event that arrives during a run but before its timer fires still gets a run", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  c.trigger(); // timer armed, run 1 in flight
  await r.finish(); // run 1 ends before the timer
  assert.equal(r.calls(), 1);
  await clock.advance(LIVE_DEBOUNCE_MS);
  assert.equal(r.calls(), 2);
});

test("a failing run does not wedge the coalescer", async () => {
  const clock = fakeClock();
  let calls = 0;
  const c = make(() => {
    calls++;
    return Promise.reject(new Error("network"));
  }, clock);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  c.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  assert.equal(calls, 2);
});

test("cancel drops the pending timer and any queued rerun", async () => {
  const clock = fakeClock();
  const r = controlledRun();
  const c = make(r.fn, clock);
  c.trigger();
  c.cancel();
  await clock.advance(LIVE_MAX_WAIT_MS * 2);
  assert.equal(r.calls(), 0);
  assert.equal(clock.pending(), 0);

  const r2 = controlledRun();
  const c2 = make(r2.fn, clock);
  c2.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS);
  c2.trigger();
  await clock.advance(LIVE_DEBOUNCE_MS); // dirty while in flight
  c2.cancel(); // unmount mid-fetch
  await r2.finish();
  await clock.advance(LIVE_MAX_WAIT_MS * 2);
  assert.equal(r2.calls(), 1, "no reload after unmount");
  c2.trigger();
  await clock.advance(LIVE_MAX_WAIT_MS * 2);
  assert.equal(r2.calls(), 1, "a cancelled coalescer stays cancelled");
});
