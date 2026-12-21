"use client";

// Disputes on home-game ledger entries (#12): row types, the pure view
// model the session panel renders, and the two FastAPI write wrappers.
//
// The rules live in api/games_disputes.py; the copies here exist only to
// decide what to SHOW, and api/test_games_disputes.py pins the shared
// vocabulary (outcomes and length limits) against this file. A dispute never
// edits the ledger: an upheld ruling links to the corrected entry that the
// existing void / re-enter flow produced.

import { loadSupabaseClient } from "../supabase/lazyClient";
import { traceHeaders } from "../observability/clientTrace";
import { supabaseConfigured } from "../supabase/env";
import { GamesApiError } from "./api";
import type { GroupPlayerRecord, GroupRole, SessionEntryRecord } from "./types";

export const DISPUTE_OUTCOMES = ["upheld", "rejected", "withdrawn"] as const;
export type DisputeOutcome = (typeof DISPUTE_OUTCOMES)[number];
export type DisputeStatus = "open" | DisputeOutcome;

export const REASON_MIN = 3;
export const REASON_MAX = 280;
export const NOTE_MAX = 280;

export interface EntryDisputeRecord {
  id: number;
  entry_id: number;
  session_id: string;
  raised_by: string;
  reason: string;
  created_at: string;
}

export interface DisputeResolutionRecord {
  id: number;
  dispute_id: number;
  outcome: DisputeOutcome;
  note: string | null;
  replacement_entry_id: number | null;
  resolved_by: string;
  resolved_at: string;
}

export interface DisputeView extends EntryDisputeRecord {
  status: DisputeStatus;
  resolution: DisputeResolutionRecord | null;
}

export const OUTCOME_LABEL: Record<DisputeStatus, string> = {
  open: "Open",
  upheld: "Upheld",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

/* ----------------------------------------------------------- pure model */

export function cleanText(text: string): string {
  return text.split(/\s+/).filter(Boolean).join(" ");
}

export function reasonError(text: string): string | null {
  const n = cleanText(text).length;
  if (n < REASON_MIN) return `Say what's wrong (at least ${REASON_MIN} characters).`;
  if (n > REASON_MAX) return `Keep it under ${REASON_MAX} characters.`;
  return null;
}

/** Join disputes to their (at most one) ruling. "Open" is derived from the
 * absence of a ruling — it is never stored. Open disputes first, oldest
 * first; then resolved ones, most recently resolved first. */
export function joinDisputes(
  disputes: EntryDisputeRecord[],
  resolutions: DisputeResolutionRecord[]
): DisputeView[] {
  const byDispute = new Map(resolutions.map((r) => [r.dispute_id, r]));
  const views: DisputeView[] = disputes.map((d) => {
    const resolution = byDispute.get(d.id) ?? null;
    return { ...d, resolution, status: resolution ? resolution.outcome : "open" };
  });
  return views.sort((a, b) => {
    if (!a.resolution !== !b.resolution) return a.resolution ? 1 : -1;
    if (!a.resolution || !b.resolution) {
      return a.created_at.localeCompare(b.created_at) || a.id - b.id;
    }
    return b.resolution.resolved_at.localeCompare(a.resolution.resolved_at) || b.id - a.id;
  });
}

export function openCount(views: DisputeView[]): number {
  return views.filter((v) => v.status === "open").length;
}

/** Entries the user may flag: live (not voided), and without an open
 * dispute of their own — the API refuses a second open one. */
export function disputableEntries(
  entries: SessionEntryRecord[],
  views: DisputeView[],
  myId: string | null
): SessionEntryRecord[] {
  const mine = new Set(
    views.filter((v) => v.status === "open" && v.raised_by === myId).map((v) => v.entry_id)
  );
  return entries.filter((e) => e.voided_at === null && !mine.has(e.id));
}

export function canResolve({
  outcome,
  role,
  isRaiser,
}: {
  outcome: DisputeOutcome;
  role: GroupRole | null;
  isRaiser: boolean;
}): boolean {
  if (outcome === "withdrawn") return isRaiser;
  return role === "owner" || role === "admin";
}

/** Entries an upheld ruling may link as the correction. */
export function replacementCandidates(
  entries: SessionEntryRecord[],
  disputedEntryId: number
): SessionEntryRecord[] {
  return entries.filter((e) => e.voided_at === null && e.id !== disputedEntryId);
}

/** A member's name as the group knows it: their claimed roster row. */
export function memberName(userId: string, players: GroupPlayerRecord[]): string {
  return players.find((p) => p.claimed_by_user_id === userId)?.display_name ?? "A member";
}

/* ------------------------------------------------------- FastAPI writes */

async function authRequest<T>(path: string, body: unknown): Promise<T> {
  if (!supabaseConfigured()) throw new GamesApiError("Supabase is not configured.");
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session) throw new GamesApiError("Your session expired. Sign in again.", 401);
  const response = await fetch(path, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${session.access_token}`,
      "Content-Type": "application/json",
      ...traceHeaders(),
    },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    let detail: unknown;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      detail = parsed.detail;
      if (typeof parsed.detail === "string") message = parsed.detail;
      // Pydantic 422s carry a list; surface the first message.
      else if (Array.isArray(parsed.detail) && parsed.detail[0]?.msg) {
        message = String(parsed.detail[0].msg).replace(/^Value error, /, "");
      }
    } catch {
      // The status is still useful when the response is not JSON.
    }
    throw new GamesApiError(message, response.status, detail);
  }
  return (await response.json()) as T;
}

export function raiseDispute(
  entryId: number,
  reason: string
): Promise<{ id: number; status: "open"; created_at: string }> {
  return authRequest(`/api/games/entries/${entryId}/disputes`, { reason });
}

export function resolveDispute(
  disputeId: number,
  input: {
    outcome: DisputeOutcome;
    note?: string | null;
    replacement_entry_id?: number | null;
  }
): Promise<{ id: number; status: DisputeOutcome }> {
  return authRequest(`/api/games/disputes/${disputeId}/resolve`, {
    outcome: input.outcome,
    note: input.note ?? null,
    replacement_entry_id: input.replacement_entry_id ?? null,
  });
}
