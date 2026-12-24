// Direct Supabase reads for ledger disputes (#12). Re-exported from
// lib/games/queries.ts — import from there. RLS (migration 0012) is
// member-SELECT-only: a non-member or ex-member gets empty results.

import type { SupabaseClient } from "@supabase/supabase-js";
import type { DisputeResolutionRecord, EntryDisputeRecord } from "../disputes";
import type { SessionStatus } from "../types";

export async function fetchSessionDisputes(
  supabase: SupabaseClient,
  sessionId: string
): Promise<EntryDisputeRecord[]> {
  const { data } = await supabase
    .from("entry_disputes")
    .select("id, entry_id, session_id, raised_by, reason, created_at")
    .eq("session_id", sessionId)
    .order("created_at")
    .order("id");
  return (data ?? []) as EntryDisputeRecord[];
}

export async function fetchDisputeResolutions(
  supabase: SupabaseClient,
  disputeIds: number[]
): Promise<DisputeResolutionRecord[]> {
  if (disputeIds.length === 0) return [];
  const { data } = await supabase
    .from("entry_dispute_resolutions")
    .select(
      "id, dispute_id, outcome, note, replacement_entry_id, resolved_by, resolved_at"
    )
    .in("dispute_id", disputeIds);
  return (data ?? []) as DisputeResolutionRecord[];
}

/** The one session field the disputes panel needs that it is not handed:
 * whether the night is live, settled or void. Null when RLS hides it. */
export async function fetchSessionStatus(
  supabase: SupabaseClient,
  sessionId: string
): Promise<SessionStatus | null> {
  const { data } = await supabase
    .from("game_sessions")
    .select("status")
    .eq("id", sessionId)
    .maybeSingle();
  return ((data as { status: SessionStatus } | null)?.status) ?? null;
}
