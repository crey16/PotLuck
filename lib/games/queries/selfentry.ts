// Direct Supabase reads for player self-entry (#14). Re-exported from
// lib/games/queries.ts — import from there.
//
// RLS (migration 0010) does the scoping: a non-member or ex-member gets
// nothing, which reads as "no claim" and the panel stays hidden. Every
// query is narrowed to the viewer's own claimed player, so the panel never
// holds anyone else's rows.

import type { SupabaseClient } from "@supabase/supabase-js";
import type { SelfEntryContext, SelfEntryRow } from "../selfentry";
import type { SessionStatus } from "../types";

/** Everything the self-entry panel needs, or null if the session is not
 * readable. `entry_source` needs migration 0014. */
export async function fetchSelfEntryContext(
  supabase: SupabaseClient,
  groupId: string,
  sessionId: string,
  uid: string
): Promise<SelfEntryContext | null> {
  const [{ data: session }, { data: player }] = await Promise.all([
    supabase
      .from("game_sessions")
      .select("status")
      .eq("id", sessionId)
      .eq("group_id", groupId)
      .maybeSingle(),
    supabase
      .from("group_players")
      .select("id, display_name")
      .eq("group_id", groupId)
      .eq("claimed_by_user_id", uid)
      .is("archived_at", null)
      .maybeSingle(),
  ]);
  if (!session) return null;
  const sessionStatus = (session as { status: SessionStatus }).status;
  const mine = (player as { id: string; display_name: string } | null) ?? null;
  if (!mine) return { sessionStatus, player: null, seated: false, entries: [] };

  const [{ data: seat }, { data: entries }] = await Promise.all([
    supabase
      .from("session_players")
      .select("player_id")
      .eq("session_id", sessionId)
      .eq("player_id", mine.id)
      .maybeSingle(),
    supabase
      .from("session_entries")
      .select(
        "id, player_id, direction, kind, amount_cents, occurred_at, created_by, entry_source, voided_at"
      )
      .eq("session_id", sessionId)
      .eq("player_id", mine.id)
      .order("occurred_at")
      .order("id"),
  ]);
  return {
    sessionStatus,
    player: mine,
    seated: Boolean(seat),
    entries: (entries ?? []) as SelfEntryRow[],
  };
}
