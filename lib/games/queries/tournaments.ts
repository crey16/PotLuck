// Direct Supabase reads for tournaments (#13). Re-exported from
// lib/games/queries.ts — import from there. RLS (migration 0013) is
// member-SELECT-only: a non-member or ex-member gets empty results, and the
// pages treat empty as not-found rather than confirming existence.
//
// Raw rows only. The prize pool, each entrant's paid-in and the results
// leaderboard are money and come from api/games_tournaments.py, never from
// arithmetic over these rows in the browser.

import type { SupabaseClient } from "@supabase/supabase-js";
import type {
  TournamentEntrantRecord,
  TournamentPayoutRecord,
  TournamentRecord,
} from "../tournaments";

const TOURNAMENT_COLUMNS =
  "id, group_id, tournament_date, name, currency, buyin_cents, addon_cents, status, payout_mode, finished_at, created_at";

export async function fetchGroupTournaments(
  supabase: SupabaseClient,
  groupId: string
): Promise<TournamentRecord[]> {
  const { data } = await supabase
    .from("group_tournaments")
    .select(TOURNAMENT_COLUMNS)
    .eq("group_id", groupId)
    .order("tournament_date", { ascending: false })
    .order("created_at", { ascending: false });
  return (data ?? []) as TournamentRecord[];
}

export async function fetchTournament(
  supabase: SupabaseClient,
  tournamentId: string
): Promise<TournamentRecord | null> {
  const { data } = await supabase
    .from("group_tournaments")
    .select(TOURNAMENT_COLUMNS)
    .eq("id", tournamentId)
    .maybeSingle();
  return (data as TournamentRecord | null) ?? null;
}

/** Entrants for one tournament or a whole group's list in one round trip. */
export async function fetchTournamentEntrants(
  supabase: SupabaseClient,
  tournamentIds: string[]
): Promise<TournamentEntrantRecord[]> {
  if (tournamentIds.length === 0) return [];
  const { data } = await supabase
    .from("tournament_entrants")
    .select("id, tournament_id, player_id, reentries, addons, finish_place")
    .in("tournament_id", tournamentIds)
    .order("id");
  return (data ?? []) as TournamentEntrantRecord[];
}

export async function fetchTournamentPayouts(
  supabase: SupabaseClient,
  tournamentIds: string[]
): Promise<TournamentPayoutRecord[]> {
  if (tournamentIds.length === 0) return [];
  const { data } = await supabase
    .from("tournament_payouts")
    .select("id, tournament_id, place, player_id, amount_cents, share_bp, paid_at")
    .in("tournament_id", tournamentIds)
    .order("place");
  return (data ?? []) as TournamentPayoutRecord[];
}
