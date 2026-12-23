// Player self-entry on a live session (M15 extra, issue #14).
//
// Pure view logic first, then the one client write wrapper. The server
// (api/games_selfentry.py) decides what may be written: it resolves the
// player from the caller's claim, so the client never sends a player id.
// What lives here is what the viewer is SHOWN — the panel must stay hidden
// for anyone the server would refuse, and offer Undo only where the
// existing void flow (api/games.py) would allow it.
//
// No "use client" directive: these helpers are importable anywhere and in
// tests. ./api IS a client module, so the write wrapper loads it lazily
// (the server/client boundary guard, components/drill/clientBoundary).

import { parseDollarsToCents } from "./money";
import type { EntryKind, SessionStatus } from "./types";

/** Mirrors api/games.py MAX_ENTRY_CENTS — the same bound as the ledger form. */
export const MAX_ENTRY_CENTS = 10_000_000;

/** session_entries.entry_source (migration 0014). NULL = unrecorded. */
export const ENTRY_SOURCES = ["ledger", "self"] as const;
export type EntrySource = (typeof ENTRY_SOURCES)[number];

export interface SelfEntryRow {
  id: number;
  player_id: string;
  direction: "in" | "out";
  kind: EntryKind;
  amount_cents: number;
  occurred_at: string;
  created_by: string;
  entry_source: EntrySource | null;
  voided_at: string | null;
}

export interface SelfEntryContext {
  sessionStatus: SessionStatus;
  /** The viewer's non-archived claimed roster player in this group. */
  player: { id: string; display_name: string } | null;
  seated: boolean;
  entries: SelfEntryRow[];
}

export type SelfEntryView =
  | { visible: false }
  | {
      visible: true;
      playerId: string;
      playerName: string;
      entries: SelfEntryRow[];
      inCents: number;
      outCents: number;
      /** Only once they have cashed out — a running "net" mid-game is a guess. */
      netCents: number | null;
    };

export function selfEntryView(
  uid: string | null,
  ctx: SelfEntryContext | null
): SelfEntryView {
  if (!uid || !ctx || ctx.sessionStatus !== "live" || !ctx.player || !ctx.seated) {
    return { visible: false };
  }
  const playerId = ctx.player.id;
  const entries = ctx.entries.filter((e) => e.player_id === playerId);
  let inCents = 0;
  let outCents = 0;
  for (const e of entries) {
    if (e.voided_at !== null) continue;
    if (e.direction === "in") inCents += e.amount_cents;
    else outCents += e.amount_cents;
  }
  return {
    visible: true,
    playerId,
    playerName: ctx.player.display_name,
    entries,
    inCents,
    outCents,
    netCents: outCents > 0 ? outCents - inCents : null,
  };
}

/** The void flow lets the recorder void their own row; a manager's
 * broader power is exercised from the main entry log, not this panel. */
export function canUndo(
  entry: SelfEntryRow,
  uid: string | null,
  sessionStatus: SessionStatus
): boolean {
  return (
    uid !== null &&
    sessionStatus === "live" &&
    entry.voided_at === null &&
    entry.created_by === uid
  );
}

const KIND_LABEL: Record<EntryKind, string> = {
  buyin: "Buy-in",
  rebuy: "Rebuy",
  addon: "Add-on",
  cashout: "Cash-out",
};

/** "Buy-in · you" or "Rebuy · host" — who is read from created_by, which
 * every write path fills; nothing is inferred from entry_source. */
export function entryLabel(entry: SelfEntryRow, uid: string | null): string {
  return `${KIND_LABEL[entry.kind]} · ${entry.created_by === uid ? "you" : "host"}`;
}

export type AmountParse = { ok: true; cents: number } | { ok: false; reason: string };

export function parseSelfAmount(text: string): AmountParse {
  const cents = parseDollarsToCents(text);
  if (cents === null) return { ok: false, reason: "Enter an amount like 60 or 60.50." };
  if (cents < 1) return { ok: false, reason: "The amount must be more than zero." };
  if (cents > MAX_ENTRY_CENTS) return { ok: false, reason: "That amount is too large." };
  return { ok: true, cents };
}

// ---------------------------------------------------------------------
// Client write — through FastAPI, like every games write.
// ---------------------------------------------------------------------

export interface SelfEntryResult {
  id: number;
  player_id: string;
  kind: EntryKind;
  direction: "in" | "out";
  occurred_at: string;
}

/**
 * Record the caller's own buy-in or cash-out. A buy-in after live money in
 * is stored as a rebuy by the server.
 *
 * The bearer-token request below duplicates lib/games/api.ts's private
 * authRequest (~25 lines), as #11 did: that helper is not exported and
 * api.ts is not this issue's file. Exporting it is a follow-up.
 */
export async function addSelfEntry(
  sessionId: string,
  input: { kind: "buyin" | "cashout"; amount_cents: number }
): Promise<SelfEntryResult> {
  const [
    { supabaseConfigured },
    { loadSupabaseClient },
    { traceHeaders },
    { GamesApiError },
  ] = await Promise.all([
    import("../supabase/env"),
    import("../supabase/lazyClient"),
    import("../observability/clientTrace"),
    import("./api"),
  ]);
  if (!supabaseConfigured()) throw new GamesApiError("Supabase is not configured.");
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session) throw new GamesApiError("Your session expired. Sign in again.", 401);
  const response = await fetch(
    `/api/games/sessions/${encodeURIComponent(sessionId)}/self-entries`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${session.access_token}`,
        "Content-Type": "application/json",
        ...traceHeaders(),
      },
      body: JSON.stringify(input),
    }
  );
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    let detail: unknown;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      detail = parsed.detail;
      if (typeof parsed.detail === "string") message = parsed.detail;
    } catch {
      // The status is still useful when the response is not JSON.
    }
    throw new GamesApiError(message, response.status, detail);
  }
  return (await response.json()) as SelfEntryResult;
}
