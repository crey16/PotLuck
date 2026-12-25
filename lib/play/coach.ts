"use client";

/**
 * The coach's client side — #59 (review) and, later, #60 (live note).
 *
 * `POST /api/coach/explain` returns a one-to-three sentence explanation of a
 * saved decision. It is written by a local model when the engine is up and
 * grounded, otherwise by a deterministic template, and the response says
 * which. This module owns everything about that call that is not React.
 */

import { loadSupabaseClient } from "../supabase/lazyClient";
import { traceHeaders } from "../observability/clientTrace";
import { supabaseConfigured } from "../supabase/env";

export type CoachMode = "live" | "review";
export type ExplainSource = "llm" | "llm_retry" | "template";

export interface CoachExplanation {
  text: string;
  source: ExplainSource;
  ai: boolean;
  cached: boolean;
}

export interface ExplanationLabel {
  text: "AI-written" | "Summary";
  isAi: boolean;
}

/**
 * The visible label. Conservative by design: if EITHER the source or the
 * `ai` flag says a model wrote it, it is labelled AI-written. Presenting
 * model text as non-AI is the one mistake this label must never make.
 */
export function explanationLabel(
  e: Pick<CoachExplanation, "source" | "ai">
): ExplanationLabel {
  const isAi = e.ai || e.source !== "template";
  return isAi ? { text: "AI-written", isAi: true } : { text: "Summary", isAi: false };
}

/**
 * Every way an explain call can end. The client never throws: the UI maps
 * each kind to exactly one state.
 */
export type ExplainOutcome =
  | ({ kind: "ok" } & CoachExplanation)
  /** 503, 401, no session, Supabase not configured: hide all coach UI. */
  | { kind: "unavailable" }
  /** 404: missing or not yours. Nothing to retry. */
  | { kind: "not_found" }
  /** Network, timeout, 422, any other status, a malformed body: retryable. */
  | { kind: "failed" };

export interface CoachClientDeps {
  fetch?: typeof globalThis.fetch;
  /** Resolves the Supabase access token, or null when signed out. */
  getAccessToken?: () => Promise<string | null>;
  /**
   * Client-side ceiling per request. The server budget is ~8 s for review,
   * retry included; 15 s leaves room for auth and a cold start.
   */
  timeoutMs?: number;
}

export interface CoachClient {
  explain(decisionId: string, mode: CoachMode): Promise<ExplainOutcome>;
  /** Whether to draw any coach UI. False on every failure; never throws. */
  status(): Promise<boolean>;
  /**
   * True once an explain call came back unavailable (503/401/no session),
   * until the next `status()` that resolves true clears it.
   */
  isUnavailable(): boolean;
}

/** Mirrors `authRequest` in `api.ts`, minus the throwing. */
async function defaultAccessToken(): Promise<string | null> {
  if (!supabaseConfigured()) return null;
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  return session?.access_token ?? null;
}

const SOURCES: readonly ExplainSource[] = ["llm", "llm_retry", "template"];

/** Validates a 200 body without trusting it. */
function parseExplanation(body: unknown): CoachExplanation | null {
  if (typeof body !== "object" || body === null || Array.isArray(body)) return null;
  const b = body as Record<string, unknown>;
  if (typeof b.text !== "string" || b.text.trim() === "") return null;
  if (!SOURCES.includes(b.source as ExplainSource)) return null;
  if (typeof b.ai !== "boolean") return null;
  return {
    text: b.text,
    source: b.source as ExplainSource,
    ai: b.ai,
    cached: b.cached === true,
  };
}

export function createCoachClient(deps: CoachClientDeps = {}): CoachClient {
  const doFetch = deps.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  const getAccessToken = deps.getAccessToken ?? defaultAccessToken;
  const timeoutMs = deps.timeoutMs ?? 15_000;

  async function token(): Promise<string | null> {
    try {
      return await getAccessToken();
    } catch {
      return null;
    }
  }

  // One request in flight per client. The engine is a single local GPU with
  // a fixed per-request budget: parallel requests slow each other into
  // timeouts, every timeout is a 503, and a 503 hides the coach. So calls
  // queue behind each other on one promise chain.
  let tail: Promise<unknown> = Promise.resolve();
  // Once the server says unavailable, queued and later calls answer without
  // touching the network — until a status check says the coach is back.
  let unavailable = false;
  // Explanations are immutable server-side (cached by decision and mode), so
  // an ok answer can be reused for the page's lifetime. Failures are not
  // memoized, so "Try again" really asks again.
  const memo = new Map<string, ExplainOutcome>();

  function explain(decisionId: string, mode: CoachMode): Promise<ExplainOutcome> {
    const key = `${mode}:${decisionId}`;
    const run = async (): Promise<ExplainOutcome> => {
      if (unavailable) return { kind: "unavailable" };
      const hit = memo.get(key);
      if (hit) return hit;
      const out = await request(decisionId, mode);
      if (out.kind === "unavailable") unavailable = true;
      if (out.kind === "ok") memo.set(key, out);
      return out;
    };
    const result = tail.then(run, run);
    tail = result;
    return result;
  }

  async function request(decisionId: string, mode: CoachMode): Promise<ExplainOutcome> {
    const access = await token();
    if (!access) return { kind: "unavailable" };

    // A plain controller + timer rather than AbortSignal.timeout: Node unrefs
    // that timer, and clearing ours on settle leaves nothing pending.
    const controller = new AbortController();
    const timer = setTimeout(
      () => controller.abort(new DOMException("coach request timed out", "TimeoutError")),
      timeoutMs
    );
    try {
      return await send(access, decisionId, mode, controller.signal);
    } finally {
      clearTimeout(timer);
    }
  }

  async function send(
    access: string,
    decisionId: string,
    mode: CoachMode,
    signal: AbortSignal
  ): Promise<ExplainOutcome> {
    let response: Response;
    try {
      response = await doFetch("/api/coach/explain", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${access}`,
          "Content-Type": "application/json",
          ...traceHeaders(),
        },
        body: JSON.stringify({ decision_id: decisionId, mode }),
        signal,
      });
    } catch {
      return { kind: "failed" };
    }

    if (response.status === 503 || response.status === 401) return { kind: "unavailable" };
    if (response.status === 404) return { kind: "not_found" };
    if (response.status !== 200) return { kind: "failed" };

    try {
      const parsed = parseExplanation(await response.json());
      return parsed ? { kind: "ok", ...parsed } : { kind: "failed" };
    } catch {
      return { kind: "failed" };
    }
  }

  // Overlapping status calls share one request: React StrictMode mounts
  // effects twice in development, and two summaries on a page would too.
  // Nothing is cached past settling, so a later call sees the engine change.
  let statusInFlight: Promise<boolean> | null = null;

  function status(): Promise<boolean> {
    if (!statusInFlight) {
      statusInFlight = fetchStatus()
        .then((available) => {
          // The latch means "unavailable since the last positive check". A
          // client outlives the page that tripped it (client-side navigation
          // keeps the module alive), so a recovered engine must reopen it —
          // otherwise the next mount draws a button that answers nothing.
          if (available) unavailable = false;
          return available;
        })
        .finally(() => {
          statusInFlight = null;
        });
    }
    return statusInFlight;
  }

  async function fetchStatus(): Promise<boolean> {
    const access = await token();
    if (!access) return false;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await doFetch("/api/coach/status", {
        method: "GET",
        headers: { Authorization: `Bearer ${access}`, ...traceHeaders() },
        signal: controller.signal,
      });
      if (response.status !== 200) return false;
      const body: unknown = await response.json();
      return (
        typeof body === "object" &&
        body !== null &&
        (body as { available?: unknown }).available === true
      );
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  return { explain, status, isUnavailable: () => unavailable };
}

/* ------------------------------------------------------------------ *
 * View model — pure, so every state is testable without React
 * ------------------------------------------------------------------ */

/** Page-level: draw nothing until the status check says yes. */
export type CoachPageStatus = "checking" | "available" | "hidden";

/** Per-decision state kept by the component, keyed by decision id. */
export type ExplainRowState =
  | { kind: "loading" }
  | { kind: "ok"; explanation: CoachExplanation }
  | { kind: "not_found" }
  | { kind: "failed" };

export type CoachRowView = "hidden" | "idle" | "loading" | "ok" | "not_found" | "failed";

/**
 * What one decision shows. Hidden unless the page status is available, the
 * decision has a server id (saved hands only — the live summary never does),
 * and it was graded: an ungraded decision only gets a template sentence that
 * repeats the "Not graded" verdict already on screen.
 */
export function coachRowView(
  status: CoachPageStatus,
  row: ExplainRowState | undefined,
  decision: { decisionId?: string; verdict: string }
): CoachRowView {
  if (status !== "available") return "hidden";
  if (!decision.decisionId) return "hidden";
  if (decision.verdict === "ungraded") return "hidden";
  return row ? row.kind : "idle";
}

/** The page's client. One per page load: the queue, memo and latch are shared. */
export const coachClient: CoachClient = createCoachClient();
