// The live-session Realtime subscription (#15). Re-exported from
// lib/games/queries.ts — import from there. Like every other home-game read
// it goes straight to Supabase from the browser under RLS: postgres_changes
// evaluates the "members read …" SELECT policies from 0010 against each
// subscriber's JWT for every change, so a non-member (or an ex-member, from
// the moment they leave) receives nothing.
//
// Payloads are ignored on purpose. The callback only says "something in this
// session changed"; the caller refetches through the ordinary reads, so a
// money figure is never built from an event body. Writes stay in FastAPI.

import type { SupabaseClient } from "@supabase/supabase-js";
import { liveBindings, liveChannelName, type LiveSignal } from "../realtime";

export type SessionChangeHandlers = {
  /** Something in the session changed. No payload, deliberately. */
  onChange: () => void;
  /** Channel lifecycle, for the connection indicator. */
  onStatus: (signal: LiveSignal) => void;
};

/**
 * Subscribe to one session's changes. Resolves to an unsubscribe function
 * that removes the channel; call it on unmount and on session change.
 */
export async function subscribeToSessionChanges(
  supabase: SupabaseClient,
  sessionId: string,
  handlers: SessionChangeHandlers
): Promise<() => void> {
  // The member-SELECT policies are `to authenticated`: an anonymous socket
  // would subscribe successfully and then hear nothing. Make sure the
  // stored session is loaded and its JWT is on the socket before joining.
  await supabase.auth.getSession();
  await supabase.realtime.setAuth();

  let channel = supabase.channel(liveChannelName(sessionId));
  for (const b of liveBindings(sessionId)) {
    channel = channel.on(
      "postgres_changes",
      { event: b.event, schema: b.schema, table: b.table, filter: b.filter },
      () => handlers.onChange()
    );
  }
  channel.subscribe((status) => handlers.onStatus(status as LiveSignal));

  return () => {
    void supabase.removeChannel(channel);
  };
}
