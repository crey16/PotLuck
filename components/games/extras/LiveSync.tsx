"use client";

// Live session sync (#15). Mounted once by SessionShell (after the session has
// loaded) and handed its `reload`. Any member's change to this session —
// an entry added or voided, a player seated, the night settled or reopened,
// a transfer marked paid — arrives over Supabase Realtime from the browser
// and triggers a coalesced, single-flight reload. The event body is never
// read: money on screen only ever comes from the RLS-scoped refetch.
//
// The indicator is quiet by design: "Live" when subscribed, "Reconnecting…"
// after a drop, and nothing at all while connecting or once it gives up — if
// Realtime is unavailable (0015 not applied, socket blocked) the page looks
// exactly as it did before this feature.

import { useEffect, useRef, useState } from "react";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import { subscribeToSessionChanges } from "@/lib/games/queries";
import {
  INITIAL_LIVE_STATE,
  createCoalescer,
  liveIndicator,
  nextLiveState,
  type LiveState,
  type LiveStatus,
} from "@/lib/games/realtime";

export type LiveSyncProps = {
  groupId: string;
  sessionId: string;
  /** Called when a remote change means the session should reload. */
  onRemoteChange: () => Promise<void>;
};

export function LiveSync({ sessionId, onRemoteChange }: LiveSyncProps) {
  // Status is stored with the session it belongs to, so a session change
  // reads as "connecting" during render instead of resetting state in an
  // effect.
  const [live, setLive] = useState<{ sessionId: string; status: LiveStatus }>({
    sessionId,
    status: INITIAL_LIVE_STATE.status,
  });
  const status = live.sessionId === sessionId ? live.status : INITIAL_LIVE_STATE.status;

  // SessionShell's reload is a fresh function every render; the channel must
  // not resubscribe on every render, so the latest one is read through a ref.
  const reloadRef = useRef(onRemoteChange);
  useEffect(() => {
    reloadRef.current = onRemoteChange;
  });

  useEffect(() => {
    if (!supabaseConfigured()) return;
    let cancelled = false;
    // Set once the channel exists. The effect can be torn down while the SDK
    // chunk or the auth lookup is still in flight, so cleanup handles both
    // orders (the LeaderboardShell pattern).
    let unsubscribe: (() => void) | null = null;
    let machine: LiveState = INITIAL_LIVE_STATE;
    const coalescer = createCoalescer(() => reloadRef.current());

    void loadSupabaseClient()
      .then((supabase) =>
        subscribeToSessionChanges(supabase, sessionId, {
          onChange: () => {
            if (!cancelled) coalescer.trigger();
          },
          onStatus: (signal) => {
            if (cancelled) return;
            const next = nextLiveState(machine, signal);
            machine = next.state;
            setLive({ sessionId, status: machine.status });
            if (next.resync) coalescer.trigger();
          },
        })
      )
      .then((unsub) => {
        if (cancelled) unsub();
        else unsubscribe = unsub;
      })
      .catch(() => {
        // No Realtime is not an error worth showing: the page still works
        // with manual refresh, as it did before. Stay hidden.
      });

    return () => {
      cancelled = true;
      coalescer.cancel();
      unsubscribe?.();
    };
  }, [sessionId]);

  const indicator = liveIndicator(status);
  if (!indicator) return null;
  return (
    <div className="live-sync" role="status" aria-live="polite">
      <span className={`blueprint live-sync-badge live-sync--${indicator.tone}`}>
        <span className="live-sync-dot" aria-hidden="true" />
        {indicator.label}
      </span>
    </div>
  );
}
