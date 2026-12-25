/**
 * Live coach notes on /play (#60): the cookie toggle, the request/visibility
 * gates and the latest-only request gate. Pure logic, kept out of PlayShell so
 * it can be unit tested (effects never run under static render).
 *
 * Like `lib/drill/oppMode.ts`, this module is deliberately NOT `"use client"`:
 * it holds plain functions and constants that any side may import. Unlike the
 * opponent mode, though, the cookie is read in the BROWSER (`document.cookie`),
 * not in the server component. Nothing on the server depends on it — the
 * toggle and the note are both invisible until the client-side
 * `GET /api/coach/status` check says the coach is available — so reading it
 * client-side costs nothing, avoids a hydration mismatch, and needs no change
 * to `app/play/page.tsx`. The choice defaults to OFF.
 *
 * Only TYPES may come from coach.ts here, never values: coach.ts is a
 * "use client" module (see components/drill/clientBoundary.test.ts).
 */

import type { CoachPageStatus } from "./coach";

export const COACH_LIVE_COOKIE = "potluck_coach_live";

const ONE_YEAR_S = 31536000;

/** Only exactly "1" means on; missing or anything else is off. */
export function parseCoachLive(value?: string): boolean {
  return value === "1";
}

/** Read the toggle out of a raw Cookie header (e.g. `document.cookie`). */
export function readCoachLive(cookieHeader: string): boolean {
  for (const part of cookieHeader.split(";")) {
    const pair = part.trim();
    const eq = pair.indexOf("=");
    if (eq === -1) continue;
    if (pair.slice(0, eq) === COACH_LIVE_COOKIE) {
      return parseCoachLive(pair.slice(eq + 1));
    }
  }
  return false;
}

export function coachLiveCookieString(on: boolean): string {
  return `${COACH_LIVE_COOKIE}=${on ? "1" : "0"}; path=/; max-age=${ONE_YEAR_S}; samesite=lax`;
}

/**
 * Persist the toggle. Blocked cookies just mean the choice lasts for this
 * page only, so failures are swallowed. With no target (server, Node) it is a
 * no-op.
 */
export function writeCoachLive(
  on: boolean,
  target: { cookie: string } | undefined = (
    globalThis as { document?: { cookie: string } }
  ).document,
): void {
  if (!target) return;
  try {
    target.cookie = coachLiveCookieString(on);
  } catch {
    // Cookies blocked: the choice still holds in component state.
  }
}

/** Whether the coach can be used on this page: the same states as #59's review. */
export type CoachLiveStatus = CoachPageStatus;

/** The header toggle is drawn only once the status check says available. */
export function toggleVisible(status: CoachLiveStatus): boolean {
  return status === "available";
}

export interface LiveRequestArgs {
  enabled: boolean;
  status: CoachLiveStatus;
  /** The server's `play_decisions.id`; absent in local mode, on replay or a failed save. */
  decisionId: string | undefined;
  verdict: string;
  replaying: boolean;
}

/** The single gate for "should this saved decision ask for a live note?" */
export function shouldRequestLiveNote(a: LiveRequestArgs): boolean {
  return (
    a.enabled &&
    a.status === "available" &&
    !!a.decisionId &&
    a.verdict !== "ungraded" &&
    !a.replaying
  );
}

export interface LiveNote<E> {
  clientDecisionId: string;
  explanation: E;
}

export interface LiveNoteViewArgs<E> {
  enabled: boolean;
  status: CoachLiveStatus;
  replaying: boolean;
  /** `clientDecisionId` of the last record in the hand's review; undefined on a new hand. */
  latestClientDecisionId: string | undefined;
  note: LiveNote<E> | null;
}

/**
 * Derived during render: the note shows only while its decision is still the
 * latest one, so a late answer for an older decision, a new hand, a replay or
 * turning the toggle off all hide it with no cleanup effect.
 */
export function liveNoteView<E>(a: LiveNoteViewArgs<E>): E | null {
  if (!a.note || !a.enabled || a.status !== "available" || a.replaying) return null;
  if (a.note.clientDecisionId !== a.latestClientDecisionId) return null;
  return a.note.explanation;
}

/** Client timeout for live explains: the server's 3 s budget plus auth and a cold start. */
export const LIVE_CLIENT_TIMEOUT_MS = 6000;

/** Which decision a live request is for: the client key (for staleness) and the server id. */
export interface LiveTarget {
  clientDecisionId: string;
  decisionId: string;
}

/** Structural outcome; Phase B narrows it to coach.ts's ExplainOutcome. */
export type LiveOutcome = { kind: string };

export interface LatestOnlyGate<O extends LiveOutcome> {
  request(t: LiveTarget, onResult: (t: LiveTarget, o: O) => void): void;
  cancelPending(): void;
}

/**
 * At most one request in flight plus one pending; a newer request replaces
 * the pending one. coach.ts's own queue is FIFO, so if decisions outrun the
 * engine it would send every stale request in turn — this gate sends only the
 * newest. A result is always delivered for a request that was sent; whether
 * it is still worth showing is `liveNoteView`'s call.
 */
export function createLatestOnlyGate<O extends LiveOutcome>(
  explain: (decisionId: string) => Promise<O>,
): LatestOnlyGate<O> {
  type Job = { t: LiveTarget; onResult: (t: LiveTarget, o: O) => void };
  let inFlight = false;
  let pending: Job | null = null;

  const send = (job: Job) => {
    inFlight = true;
    void explain(job.t.decisionId).then(
      (outcome) => {
        inFlight = false;
        job.onResult(job.t, outcome);
        if (outcome.kind === "unavailable") pending = null;
        drain();
      },
      () => {
        // coach.ts never rejects; if something does, just free the gate.
        inFlight = false;
        drain();
      },
    );
  };

  const drain = () => {
    if (inFlight || !pending) return;
    const next = pending;
    pending = null;
    send(next);
  };

  return {
    request(t, onResult) {
      pending = { t, onResult };
      drain();
    },
    cancelPending() {
      pending = null;
    },
  };
}

/**
 * The integration seam PlayShell calls after a save: forwards to the gate
 * only when `shouldRequestLiveNote` allows it. Never awaited by the caller.
 */
export function maybeRequestLiveNote<O extends LiveOutcome>(
  gate: LatestOnlyGate<O>,
  args: LiveRequestArgs,
  t: LiveTarget,
  onResult: (t: LiveTarget, o: O) => void,
): void {
  if (!shouldRequestLiveNote(args)) return;
  gate.request(t, onResult);
}

/**
 * How long after the coach went away mid-session (a 503 or 401 on a live
 * explain) before /play asks `GET /api/coach/status` again. coach.ts's client
 * reopens its "unavailable" latch when status says yes, so a transient engine
 * hiccup is not a permanent dead state; the back-off keeps a really-down
 * engine from costing a status call on every hand.
 */
export const COACH_RECHECK_MS = 30_000;

/** `lostAtMs` is when the coach was lost mid-session, or null if it never was. */
export function shouldRecheckCoach(lostAtMs: number | null, nowMs: number): boolean {
  return lostAtMs !== null && nowMs - lostAtMs >= COACH_RECHECK_MS;
}
