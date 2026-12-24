"use client";

// Player self-entry on a live session (#14). A player who has claimed
// their roster row and is seated sees their own buy-ins and cash-out and a
// compact form to add more; everyone else sees nothing. The server
// (api/games_selfentry.py) resolves the player from the claim — this panel
// never sends a player id — and owners/admins still correct anything
// through the main entry log's Void.
//
// The panel loads its own narrow reads (lib/games/queries/selfentry.ts)
// because SessionShell passes only ids. It refetches whenever SessionShell's
// `version` changes (after any write that reloads the session, including a
// host's entry for this player) and when the tab regains focus.

import { useEffect, useState } from "react";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import { fetchSelfEntryContext } from "@/lib/games/queries";
import { GamesApiError, voidEntry } from "@/lib/games/api";
import { formatCents } from "@/lib/games/money";
import {
  addSelfEntry,
  canUndo,
  entryLabel,
  parseSelfAmount,
  selfEntryView,
  type SelfEntryContext,
} from "@/lib/games/selfentry";

export type SelfEntryProps = {
  groupId: string;
  sessionId: string;
  /** Changes after every SessionShell reload; a change refetches the panel. */
  version?: number;
  /** Called after a write so the session reloads from the source of truth. */
  onChanged: () => Promise<void>;
};

function errorMessage(e: unknown): string {
  return e instanceof GamesApiError ? e.message : "Something went wrong.";
}

export function SelfEntry({ groupId, sessionId, version, onChanged }: SelfEntryProps) {
  const [uid, setUid] = useState<string | null>(null);
  const [ctx, setCtx] = useState<SelfEntryContext | null>(null);
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // setState only in async callbacks — never synchronously in an effect.
  function reload(): Promise<void> {
    return loadSupabaseClient()
      .then(async (supabase) => {
        const {
          data: { session },
        } = await supabase.auth.getSession();
        const id = session?.user?.id ?? null;
        const loaded = id
          ? await fetchSelfEntryContext(supabase, groupId, sessionId, id)
          : null;
        return { id, loaded };
      })
      .then(({ id, loaded }) => {
        setUid(id);
        setCtx(loaded);
      })
      .catch(() => {
        // A failed read hides the panel; the main ledger is unaffected.
        setCtx(null);
      });
  }

  useEffect(() => {
    if (!supabaseConfigured()) return;
    void reload();
    const onVisible = () => {
      if (document.visibilityState === "visible") void reload();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groupId, sessionId, version]);

  const view = selfEntryView(uid, ctx);
  if (!view.visible || !ctx) return null;

  const parsed = parseSelfAmount(amount);
  const showReason = amount.trim() !== "" && !parsed.ok;

  async function run(write: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await write();
      await reload();
      await onChanged();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  function submit(kind: "buyin" | "cashout") {
    if (!parsed.ok) return;
    const cents = parsed.cents;
    void run(async () => {
      await addSelfEntry(sessionId, { kind, amount_cents: cents });
      setAmount("");
    });
  }

  return (
    <section className="blueprint selfentry" aria-labelledby="selfentry-title">
      <div className="selfentry-head">
        <h2 id="selfentry-title" className="selfentry-title">
          Your seat · {view.playerName}
        </h2>
        <span className="selfentry-totals">
          in {formatCents(view.inCents)}
          {view.outCents > 0 ? ` · out ${formatCents(view.outCents)}` : ""}
          {view.netCents !== null ? (
            <strong className={view.netCents >= 0 ? "selfentry-up" : "selfentry-down"}>
              {" "}
              {formatCents(view.netCents, true)}
            </strong>
          ) : null}
        </span>
      </div>

      {view.entries.length > 0 ? (
        <ul className="selfentry-list">
          {view.entries.map((e) => {
            const voided = e.voided_at !== null;
            return (
              <li key={e.id} className={voided ? "selfentry-row selfentry-void" : "selfentry-row"}>
                <span className="selfentry-time">
                  {new Date(e.occurred_at).toLocaleTimeString([], {
                    hour: "numeric",
                    minute: "2-digit",
                  })}
                </span>
                <span className="selfentry-what">{entryLabel(e, uid)}</span>
                <span className="selfentry-amount">
                  {e.direction === "out" ? "−" : "+"}
                  {formatCents(e.amount_cents)}
                </span>
                {canUndo(e, uid, ctx.sessionStatus) ? (
                  <button
                    className="btn btn-ghost selfentry-undo"
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm("Undo this entry? It stays in the log, struck through.")) return;
                      void run(() => voidEntry(e.id));
                    }}
                  >
                    Undo
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-dim selfentry-note">Nothing entered for you yet tonight.</p>
      )}

      <div className="selfentry-form">
        <label className="selfentry-label" htmlFor="selfentry-amount">
          Amount
        </label>
        <input
          id="selfentry-amount"
          className="input selfentry-input"
          inputMode="decimal"
          placeholder="60"
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
          aria-invalid={showReason}
        />
        <div className="selfentry-buttons">
          <button
            className="btn btn-secondary"
            disabled={busy || !parsed.ok}
            onClick={() => submit("buyin")}
          >
            {view.inCents > 0 ? "Rebuy" : "Buy in"}
          </button>
          <button
            className="btn btn-ghost"
            disabled={busy || !parsed.ok}
            onClick={() => submit("cashout")}
          >
            Cash out
          </button>
        </div>
      </div>
      {showReason && !parsed.ok ? <p className="selfentry-error">{parsed.reason}</p> : null}
      {error ? <p className="selfentry-error">{error}</p> : null}
    </section>
  );
}
