// Direct Supabase reads for payment links (#11). Re-exported from
// lib/games/queries.ts — import from there.
//
// RLS (migration 0011) does the scoping: an active member sees a handle
// only while the user who wrote it still holds that roster claim, so a
// stale handle — the claim moved, or the account went — never comes back
// from here at all. A non-member gets nothing.

import type { SupabaseClient } from "@supabase/supabase-js";
import type { PaymentHandleRecord } from "../payments";

export interface SessionPaymentContext {
  group_id: string;
  group_name: string;
  session_date: string;
  currency: string;
}

/** The session's group, date and currency — what a payment memo needs. */
export async function fetchSessionPaymentContext(
  supabase: SupabaseClient,
  sessionId: string
): Promise<SessionPaymentContext | null> {
  const { data: session } = await supabase
    .from("game_sessions")
    .select("group_id, session_date, currency")
    .eq("id", sessionId)
    .maybeSingle();
  if (!session) return null;
  const s = session as { group_id: string; session_date: string; currency: string };
  const { data: group } = await supabase
    .from("poker_groups")
    .select("name")
    .eq("id", s.group_id)
    .maybeSingle();
  if (!group) return null;
  return {
    group_id: s.group_id,
    group_name: (group as { name: string }).name,
    session_date: s.session_date,
    currency: s.currency,
  };
}

/** The roster row this user has claimed in the group, if any. */
export async function fetchMyClaimedPlayerId(
  supabase: SupabaseClient,
  groupId: string,
  userId: string
): Promise<string | null> {
  const { data } = await supabase
    .from("group_players")
    .select("id")
    .eq("group_id", groupId)
    .eq("claimed_by_user_id", userId)
    .maybeSingle();
  return (data as { id: string } | null)?.id ?? null;
}

export async function fetchPaymentHandles(
  supabase: SupabaseClient,
  playerIds: string[]
): Promise<PaymentHandleRecord[]> {
  if (playerIds.length === 0) return [];
  const { data } = await supabase
    .from("group_player_payment_handles")
    .select("player_id, provider, handle")
    .in("player_id", playerIds);
  return (data ?? []) as PaymentHandleRecord[];
}
