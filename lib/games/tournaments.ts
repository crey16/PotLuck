"use client";

// Home game tournaments (#13): row types, the pure view helpers the pages
// render, and the FastAPI wrappers.
//
// THE PAYOUT MATH IS NOT HERE. Prize pool, percent → cents, the remainder
// rule and the payouts-equal-pool check live only in
// api/games_tournaments.py; this file parses what the owner typed (a
// percentage into integer basis points, by string, never by float) and the
// pages format the cents the API returns. api/test_games_tournaments.py
// pins the shared limits against this file and checks that it never turns a
// share into money.
//
// "use client" because it imports GamesApiError (a value) from the client
// module lib/games/api.ts — components/drill/clientBoundary.test.ts enforces
// that a module importing client values is itself a client module.

import { loadSupabaseClient } from "../supabase/lazyClient";
import { traceHeaders } from "../observability/clientTrace";
import { supabaseConfigured } from "../supabase/env";
import { GamesApiError } from "./api";
import { parseDollarsToCents } from "./money";

export const PAYOUT_MODES = ["percent", "amount"] as const;
export type PayoutMode = (typeof PAYOUT_MODES)[number];
export type TournamentStatus = "open" | "finished" | "void";

export const MAX_BUYIN_CENTS = 1_000_000;
export const MAX_REENTRIES = 20;
export const MAX_ADDONS = 5;
export const MAX_ENTRANTS = 60;

/* ------------------------------------------------------------ row types */

export interface TournamentRecord {
  id: string;
  group_id: string;
  tournament_date: string;
  name: string | null;
  currency: string;
  buyin_cents: number;
  addon_cents: number | null;
  status: TournamentStatus;
  payout_mode: PayoutMode | null;
  finished_at: string | null;
  created_at: string;
}

export interface TournamentEntrantRecord {
  id: number;
  tournament_id: string;
  player_id: string;
  reentries: number;
  addons: number;
  finish_place: number | null;
}

export interface TournamentPayoutRecord {
  id: number;
  tournament_id: string;
  place: number;
  player_id: string;
  amount_cents: number;
  share_bp: number | null;
  paid_at: string | null;
}

/** GET /api/games/tournaments/{id}/summary — money computed server-side. */
export interface TournamentSummary {
  status: TournamentStatus;
  prize_pool_cents: number;
  entries: number;
  entrants: {
    player_id: string;
    reentries: number;
    addons: number;
    finish_place: number | null;
    entries: number;
    paid_in_cents: number;
    won_cents: number | null;
    profit_cents: number | null;
  }[];
}

export interface PayoutPreview {
  prize_pool_cents: number;
  payouts: { place: number; amount_cents: number; share_bp: number | null }[];
}

export interface TournamentBoardRow {
  player_id: string;
  tournaments: number;
  itm: number;
  wins: number;
  best_finish: number | null;
  paid_in_cents: number;
  won_cents: number;
  profit_cents: number;
}

export interface TournamentBoard {
  rows: TournamentBoardRow[];
  tournaments: number;
}

/* ----------------------------------------------------------- pure model */

/** Parse a typed percentage ("50", "33.33", "12.5%") to integer basis
 * points, or null. Digits are handled as strings so 33.33 is exactly 3333. */
export function parsePercentToBp(input: string): number | null {
  const cleaned = input.trim().replace(/%$/, "").trim();
  const match = /^(\d{1,3})(?:\.(\d{1,2}))?$/.exec(cleaned);
  if (!match) return null;
  const whole = Number.parseInt(match[1], 10);
  const frac = Number.parseInt((match[2] ?? "").padEnd(2, "0"), 10);
  const bp = whole * 100 + frac;
  return bp >= 1 && bp <= 10000 ? bp : null;
}

/** 5000 → "50%", 3333 → "33.33%", 1250 → "12.5%". Formatting only. */
export function bpToPercentLabel(bp: number): string {
  const whole = (bp - (bp % 100)) / 100;
  const frac = String(bp % 100).padStart(2, "0").replace(/0+$/, "");
  return frac ? `${whole}.${frac}%` : `${whole}%`;
}

export function ordinal(n: number): string {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${n}th`;
  switch (n % 10) {
    case 1:
      return `${n}st`;
    case 2:
      return `${n}nd`;
    case 3:
      return `${n}rd`;
    default:
      return `${n}th`;
  }
}

/** Common structures by field size. A starting point the owner edits, not
 * a rule — every value is still sent to the API, which does the money. */
export function suggestedPercents(entrants: number): number[] {
  if (entrants <= 3) return [10000];
  if (entrants <= 6) return [6500, 3500];
  if (entrants <= 12) return [5000, 3000, 2000];
  if (entrants <= 20) return [4000, 2500, 1700, 1100, 700];
  return [3500, 2200, 1500, 1100, 900, 800];
}

/** The sum of typed percentages, for the "must total 100%" hint. This adds
 * basis points the owner typed; it never touches the pool. */
export function totalBp(values: (number | null)[]): number {
  return values.reduce<number>((sum, v) => sum + (v ?? 0), 0);
}

export interface PlaceRow {
  /** What the owner typed: a percentage or a dollar amount. */
  value: string;
  /** Who finished in this place ("" until chosen). */
  playerId: string;
}

export type FinishInput =
  | { ok: true; values: number[]; places: { player_id: string; place: number }[] }
  | { ok: false; error: string };

/** Parse each typed value to integer basis points (percent) or cents
 * (amount). Parsing only: whether the structure pays out the pool is the
 * API's call. */
export function parseStructureValues(
  mode: PayoutMode,
  rows: Pick<PlaceRow, "value">[]
): { ok: true; values: number[] } | { ok: false; error: string } {
  if (rows.length === 0) return { ok: false, error: "Add at least one paid place." };
  const values: number[] = [];
  for (const [i, row] of rows.entries()) {
    const parsed = mode === "percent" ? parsePercentToBp(row.value) : parseDollarsToCents(row.value);
    if (parsed === null || parsed <= 0) {
      return {
        ok: false,
        error:
          mode === "percent"
            ? `Enter a percentage for ${ordinal(i + 1)} (e.g. 50 or 33.33).`
            : `Enter a dollar amount for ${ordinal(i + 1)}.`,
      };
    }
    values.push(parsed);
  }
  return { ok: true, values };
}

/** Turn the finish form into the API body: the parsed structure plus each
 * paid place paired with its finisher. */
export function buildFinishInput(mode: PayoutMode, rows: PlaceRow[]): FinishInput {
  const parsed = parseStructureValues(mode, rows);
  if (!parsed.ok) return parsed;
  const seen = new Set<string>();
  const places: { player_id: string; place: number }[] = [];
  for (const [i, row] of rows.entries()) {
    if (!row.playerId) return { ok: false, error: `Choose who finished ${ordinal(i + 1)}.` };
    if (seen.has(row.playerId)) return { ok: false, error: PAYOUT_ERROR_COPY.duplicate_player };
    seen.add(row.playerId);
    places.push({ player_id: row.playerId, place: i + 1 });
  }
  return { ok: true, values: parsed.values, places };
}

export const STATUS_LABEL: Record<TournamentStatus, string> = {
  open: "Open",
  finished: "Finished",
  void: "Void",
};

/** Human copy for the API's stable error codes (422 detail.error). */
export const PAYOUT_ERROR_COPY: Record<string, string> = {
  empty: "Add at least one paid place.",
  non_positive: "Every paid place needs a positive amount.",
  increasing: "A lower place can’t pay more than a higher one.",
  empty_pool: "Nobody has paid in yet.",
  percent_total: "The percentages must add up to exactly 100%.",
  payout_mismatch: "The payouts must add up to the prize pool exactly.",
  zero_payout: "The pool is too small to pay that many places.",
  too_many_paid: "More paid places than players.",
  tie: "Two players can’t share a place. Record a chop as fixed amounts.",
  unfilled_place: "Every paid place needs a finisher.",
  not_entrant: "A finisher isn’t entered in this tournament.",
  bad_place: "A place is outside the field.",
  duplicate_player: "A player is listed in two places.",
};

export function payoutErrorMessage(e: unknown): string {
  if (e instanceof GamesApiError) {
    const d = e.detail as { error?: string } | undefined;
    if (d && typeof d === "object" && d.error && PAYOUT_ERROR_COPY[d.error]) {
      return PAYOUT_ERROR_COPY[d.error];
    }
    return e.message;
  }
  return "Something went wrong.";
}

export function tournamentTitle(t: Pick<TournamentRecord, "name" | "tournament_date">): string {
  return t.name ?? `Tournament ${t.tournament_date}`;
}

/* ------------------------------------------------------- FastAPI calls */

async function authRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  if (!supabaseConfigured()) throw new GamesApiError("Supabase is not configured.");
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session) throw new GamesApiError("Your session expired. Sign in again.", 401);
  const response = await fetch(path, {
    ...init,
    headers: {
      Authorization: `Bearer ${session.access_token}`,
      "Content-Type": "application/json",
      ...traceHeaders(),
      ...init.headers,
    },
  });
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    let detail: unknown;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      detail = parsed.detail;
      if (typeof parsed.detail === "string") message = parsed.detail;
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

const post = <T>(path: string, body?: unknown) =>
  authRequest<T>(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export function createTournament(
  groupId: string,
  input: {
    tournament_date: string;
    buyin_cents: number;
    addon_cents: number | null;
    player_ids: string[];
    name?: string | null;
  }
): Promise<{ id: string }> {
  return post(`/api/games/groups/${groupId}/tournaments`, input);
}

export function addEntrant(tournamentId: string, playerId: string): Promise<{ status: "entered" }> {
  return post(`/api/games/tournaments/${tournamentId}/entrants`, { player_id: playerId });
}

export function setEntrantCounts(
  tournamentId: string,
  playerId: string,
  counts: { reentries: number; addons: number }
): Promise<{ status: "updated" }> {
  return post(`/api/games/tournaments/${tournamentId}/entrants/${playerId}/counts`, counts);
}

export function removeEntrant(tournamentId: string, playerId: string): Promise<{ status: "removed" }> {
  return post(`/api/games/tournaments/${tournamentId}/entrants/${playerId}/remove`);
}

export function fetchTournamentSummary(tournamentId: string): Promise<TournamentSummary> {
  return authRequest(`/api/games/tournaments/${tournamentId}/summary`);
}

export function previewPayouts(
  tournamentId: string,
  structure: { mode: PayoutMode; values: number[] }
): Promise<PayoutPreview> {
  return post(`/api/games/tournaments/${tournamentId}/payout-preview`, structure);
}

export function finishTournament(
  tournamentId: string,
  input: {
    mode: PayoutMode;
    values: number[];
    places: { player_id: string; place: number }[];
  }
): Promise<{ status: "finished" }> {
  return post(`/api/games/tournaments/${tournamentId}/finish`, input);
}

export function reopenTournament(tournamentId: string): Promise<{ status: "open" }> {
  return post(`/api/games/tournaments/${tournamentId}/reopen`);
}

export function voidTournament(tournamentId: string): Promise<{ status: "void" }> {
  return post(`/api/games/tournaments/${tournamentId}/void`);
}

export function markPayoutPaid(
  payoutId: number,
  paid: boolean
): Promise<{ status: "paid" | "unpaid" }> {
  return post(`/api/games/tournament-payouts/${payoutId}/paid`, { paid });
}

export function fetchTournamentBoard(groupId: string): Promise<TournamentBoard> {
  return authRequest(`/api/games/groups/${groupId}/tournaments/leaderboard`);
}
