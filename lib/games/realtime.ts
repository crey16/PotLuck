// Live session sync (#15) — the pure parts. No Supabase import here: the
// subscription itself lives in lib/games/queries/live.ts (the reads rule) and
// the component in components/games/extras/LiveSync.tsx. Pinned by
// realtime.test.ts.
//
// The one rule everything else serves: a Realtime payload is a NUDGE, never
// data. Every change ends in a full refetch through the RLS-scoped reads, so
// no money figure on screen is ever assembled from an event body.

export const LIVE_DEBOUNCE_MS = 300;
/** A steady trickle of events must not postpone the reload forever. */
export const LIVE_MAX_WAIT_MS = 2000;
/** Consecutive channel failures after which the indicator just disappears. */
export const LIVE_GIVE_UP_AFTER = 3;

// ---------------------------------------------------------------------------
// Channel config
// ---------------------------------------------------------------------------

export type LiveTable =
  | "game_sessions"
  | "session_players"
  | "session_entries"
  | "session_settlements";

export type LiveBinding = {
  event: "INSERT" | "UPDATE";
  schema: "public";
  table: LiveTable;
  filter: string;
};

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function checkSessionId(sessionId: string): string {
  // The id is spliced into a PostgREST-style filter string; anything that is
  // not a bare uuid is refused rather than escaped.
  if (!UUID.test(sessionId)) throw new Error(`invalid session id for live sync`);
  return sessionId;
}

export function liveChannelName(sessionId: string): string {
  return `games-session-${checkSessionId(sessionId)}`;
}

/**
 * The changes a live session page listens to, each filtered to this session.
 *
 * DELETE is deliberately absent. Realtime cannot filter DELETE events, and
 * with the default replica identity they carry only the primary key, so a
 * DELETE binding would mean hearing every group's deletes. The only delete a
 * session sees — reopen clears session_settlements — happens in the same
 * transaction as an UPDATE of the game_sessions row, which is heard.
 */
export function liveBindings(sessionId: string): LiveBinding[] {
  const id = checkSessionId(sessionId);
  const bySession = (table: LiveTable, event: LiveBinding["event"]): LiveBinding => ({
    event,
    schema: "public",
    table,
    filter: `session_id=eq.${id}`,
  });
  return [
    // settle / reopen / void-night: status, settled_at, settlement_mode.
    { event: "UPDATE", schema: "public", table: "game_sessions", filter: `id=eq.${id}` },
    bySession("session_players", "INSERT"), // a player seated
    bySession("session_players", "UPDATE"), // left_at
    bySession("session_entries", "INSERT"), // buy-in, rebuy, add-on, cash-out
    bySession("session_entries", "UPDATE"), // void
    bySession("session_settlements", "INSERT"), // settle produced transfers
    bySession("session_settlements", "UPDATE"), // mark paid / unpaid
  ];
}

// ---------------------------------------------------------------------------
// Connection state machine
// ---------------------------------------------------------------------------

/** What `channel.subscribe(cb)` reports (REALTIME_SUBSCRIBE_STATES). */
export type LiveSignal = "SUBSCRIBED" | "TIMED_OUT" | "CHANNEL_ERROR" | "CLOSED";

/**
 * connecting   — not yet subscribed; hidden.
 * live         — subscribed; "Live".
 * reconnecting — was live, the channel dropped, the client is retrying.
 * off          — gave up or closed; hidden. Not terminal.
 */
export type LiveStatus = "connecting" | "live" | "reconnecting" | "off";

export type LiveState = {
  status: LiveStatus;
  /** Consecutive failures since the last SUBSCRIBED. */
  failures: number;
  everConnected: boolean;
};

export const INITIAL_LIVE_STATE: LiveState = {
  status: "connecting",
  failures: 0,
  everConnected: false,
};

/**
 * Fold one subscribe signal into the state. `resync` is true when the channel
 * comes back after a drop: changes made while it was down were never
 * delivered, so the page must refetch once.
 */
export function nextLiveState(
  state: LiveState,
  signal: LiveSignal
): { state: LiveState; resync: boolean } {
  switch (signal) {
    case "SUBSCRIBED":
      return {
        state: { status: "live", failures: 0, everConnected: true },
        resync: state.everConnected && state.status !== "live",
      };
    case "TIMED_OUT":
    case "CHANNEL_ERROR": {
      const failures = state.failures + 1;
      let status: LiveStatus;
      if (state.status === "off" || failures >= LIVE_GIVE_UP_AFTER) status = "off";
      // Never connected: most likely the tables are not published (0015 not
      // applied). Stay hidden so the page looks exactly as it did before.
      else if (!state.everConnected) status = "connecting";
      else status = "reconnecting";
      return { state: { ...state, status, failures }, resync: false };
    }
    case "CLOSED":
      return { state: { ...state, status: "off" }, resync: false };
  }
}

export function liveIndicator(
  status: LiveStatus
): { label: string; tone: "live" | "reconnecting" } | null {
  if (status === "live") return { label: "Live", tone: "live" };
  if (status === "reconnecting") return { label: "Reconnecting…", tone: "reconnecting" };
  return null;
}

// ---------------------------------------------------------------------------
// Coalescer
// ---------------------------------------------------------------------------

export type CoalescerOptions = {
  delayMs?: number;
  maxWaitMs?: number;
  now?: () => number;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (id: unknown) => void;
};

export type Coalescer = {
  /** Note that something changed; the run happens later, at most once per burst. */
  trigger(): void;
  /** Drop any pending or queued run. Permanent — used on unmount. */
  cancel(): void;
};

/**
 * Trailing debounce with a max wait, plus single flight: `run` is never
 * called while a previous call is still pending. A trigger that lands
 * mid-run queues exactly one more run, started when the current one
 * settles, so the last data applied is always fetched after the last
 * change — two overlapping reloads could otherwise finish out of order and
 * paint the older ledger over the newer one.
 */
export function createCoalescer(
  run: () => Promise<void>,
  opts: CoalescerOptions = {}
): Coalescer {
  const delayMs = opts.delayMs ?? LIVE_DEBOUNCE_MS;
  const maxWaitMs = opts.maxWaitMs ?? LIVE_MAX_WAIT_MS;
  const now = opts.now ?? (() => Date.now());
  const setTimer = opts.setTimer ?? ((fn, ms) => setTimeout(fn, ms));
  const clearTimer =
    opts.clearTimer ?? ((id) => clearTimeout(id as ReturnType<typeof setTimeout>));

  let timer: unknown = null;
  let firstTriggerAt: number | null = null;
  let inFlight = false;
  let dirty = false;
  let cancelled = false;

  function start() {
    if (cancelled) return;
    if (inFlight) {
      dirty = true;
      return;
    }
    inFlight = true;
    dirty = false;
    let p: Promise<void>;
    try {
      p = Promise.resolve(run());
    } catch (e) {
      p = Promise.reject(e);
    }
    p.catch(() => {
      // The caller owns error display (SessionShell's reload sets its own
      // state); a failed reload must not stop the next one.
    }).finally(() => {
      inFlight = false;
      if (dirty && !cancelled) start();
    });
  }

  function fire() {
    timer = null;
    firstTriggerAt = null;
    start();
  }

  return {
    trigger() {
      if (cancelled) return;
      const t = now();
      firstTriggerAt ??= t;
      if (timer !== null) clearTimer(timer);
      const wait = Math.max(0, Math.min(delayMs, firstTriggerAt + maxWaitMs - t));
      timer = setTimer(fire, wait);
    },
    cancel() {
      cancelled = true;
      dirty = false;
      if (timer !== null) clearTimer(timer);
      timer = null;
    },
  };
}
