"use client";

// Tap-to-pay links on the settle-up list (#11). Mounted inside
// SettlementList by the foundation issue (#2), below the transfer rows.
//
// What it shows: for every UNPAID transfer whose payee has stored a handle,
// one button per provider that opens the payment app prefilled with the
// payee, the amount and (Venmo only) a memo. The viewer's own payments come
// first. Paying still happens in the provider's app and ticking the row
// paid stays manual — no money moves through PotLuck.
//
// The amount is the stored settlement row's amount_cents, exactly as
// api/games.py produced it; nothing here recomputes money.
//
// Below the links, a viewer who has claimed a roster name can set where
// THEY get paid. Only the claimer can — see api/games_payments.py for why
// not even the group owner may set someone else's handle.

import { useEffect, useState } from "react";
import { supabaseConfigured } from "@/lib/supabase/env";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import {
  fetchMyClaimedPlayerId,
  fetchPaymentHandles,
  fetchSessionPaymentContext,
} from "@/lib/games/queries";
import { GamesApiError } from "@/lib/games/api";
import { formatCents } from "@/lib/games/money";
import {
  PAYMENT_PROVIDERS,
  PROVIDER_LABEL,
  PROVIDER_RULE,
  PROVIDER_SIGIL,
  handlesByPlayer,
  normalizeHandle,
  paymentLinksFor,
  paymentMemo,
  setPaymentHandles,
  type HandleSet,
  type PaymentProvider,
} from "@/lib/games/payments";
import type { SettlementRecord } from "@/lib/games/types";

export type PaymentLinksProps = {
  sessionId: string;
  settlements: SettlementRecord[];
  playerNames: Map<string, string>;
};

/* ------------------------------------------------------------ pure view */

export type PaymentLinksViewProps = {
  settlements: SettlementRecord[];
  playerNames: Map<string, string>;
  handles: Map<string, HandleSet>;
  memo: string;
  currency: string;
  myPlayerId: string | null;
};

export function PaymentLinksView({
  settlements,
  playerNames,
  handles,
  memo,
  currency,
  myPlayerId,
}: PaymentLinksViewProps) {
  const unpaid = settlements.filter((s) => s.paid_at === null);
  const rows = unpaid
    .map((s) => ({
      s,
      links: paymentLinksFor(handles.get(s.to_player_id), s.amount_cents, currency, memo),
      mine: myPlayerId !== null && s.from_player_id === myPlayerId,
    }))
    .filter((r) => r.links.length > 0)
    // Stable: the viewer's own payments first, otherwise the API's order.
    .sort((a, b) => Number(b.mine) - Number(a.mine));

  if (rows.length === 0) return null;

  return (
    <div className="pay-links" aria-label="Tap to pay">
      <span className="label">Tap to pay</span>
      {rows.map(({ s, links, mine }) => {
        const to = playerNames.get(s.to_player_id) ?? "?";
        const from = mine ? "You" : playerNames.get(s.from_player_id) ?? "?";
        return (
          <div key={s.id} className={`pay-row${mine ? " pay-row-mine" : ""}`}>
            <span className="pay-row-who">
              {from} → {to}{" "}
              <span className="pay-row-amount">{formatCents(s.amount_cents)}</span>
            </span>
            <span className="pay-row-buttons">
              {links.map((link) => (
                <a
                  key={link.provider}
                  className={`btn ${mine ? "btn-primary" : "btn-secondary"} pay-btn`}
                  href={link.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  aria-label={`Pay ${to} ${formatCents(s.amount_cents)} with ${link.label}`}
                >
                  {link.label}
                </a>
              ))}
            </span>
          </div>
        );
      })}
      <p className="pay-note text-dim">
        Opens the app with the amount filled in — confirm there, then tick the
        payment off above.
      </p>
    </div>
  );
}

/* ------------------------------------------------------- handle editor */

function errorMessage(e: unknown): string {
  return e instanceof GamesApiError ? e.message : "Something went wrong.";
}

export function HandleEditor({
  playerId,
  initial,
  owedToMe,
  onSaved,
}: {
  playerId: string;
  initial: HandleSet;
  /** An unpaid transfer pays this viewer — worth prompting for a handle. */
  owedToMe: boolean;
  onSaved: () => void;
}) {
  const [values, setValues] = useState<Record<PaymentProvider, string>>(() => ({
    venmo: initial.venmo ?? "",
    cashapp: initial.cashapp ?? "",
    paypal: initial.paypal ?? "",
  }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const hasAny = PAYMENT_PROVIDERS.some((p) => initial[p]);
  const invalid = PAYMENT_PROVIDERS.filter(
    (p) => values[p].trim() !== "" && normalizeHandle(p, values[p]) === null
  );

  async function onSave() {
    if (busy || invalid.length > 0) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    const next: HandleSet = {};
    for (const p of PAYMENT_PROVIDERS) {
      const n = values[p].trim() === "" ? null : normalizeHandle(p, values[p]);
      if (n) next[p] = n;
    }
    try {
      await setPaymentHandles(playerId, next);
      setSaved(true);
      onSaved();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="pay-editor" open={owedToMe && !hasAny}>
      <summary>
        {hasAny
          ? "Your payment handles"
          : owedToMe
            ? "Add a payment handle so they can pay you"
            : "Add a payment handle"}
      </summary>
      <div className="pay-editor-body">
        {PAYMENT_PROVIDERS.map((p) => {
          const bad = invalid.includes(p);
          const id = `pay-handle-${p}`;
          return (
            <label key={p} className="pay-field" htmlFor={id}>
              <span className="pay-field-name">{PROVIDER_LABEL[p]}</span>
              <span className="pay-field-input">
                <span className="pay-field-sigil" aria-hidden="true">
                  {PROVIDER_SIGIL[p]}
                </span>
                <input
                  id={id}
                  className="input"
                  inputMode="text"
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  maxLength={64}
                  value={values[p]}
                  aria-invalid={bad}
                  aria-describedby={bad ? `${id}-rule` : undefined}
                  onChange={(e) => {
                    const v = e.target.value;
                    setValues((prev) => ({ ...prev, [p]: v }));
                    setSaved(false);
                  }}
                />
              </span>
              {bad ? (
                <span id={`${id}-rule`} className="pay-field-rule">
                  {PROVIDER_RULE[p]}
                </span>
              ) : null}
            </label>
          );
        })}
        <p className="pay-note text-dim">
          Only you can set these. Everyone in this group can see them.
        </p>
        {error ? <p className="pay-error">{error}</p> : null}
        <div className="pay-editor-actions">
          {saved ? <span className="text-dim">Saved.</span> : null}
          <button
            className="btn btn-secondary"
            disabled={busy || invalid.length > 0}
            onClick={() => void onSave()}
          >
            Save
          </button>
        </div>
      </div>
    </details>
  );
}

/* ------------------------------------------------------- data + mount */

type Loaded = {
  memo: string;
  currency: string;
  myPlayerId: string | null;
  handles: Map<string, HandleSet>;
};

async function load(sessionId: string, payeeIds: string[]): Promise<Loaded | null> {
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  const uid = session?.user?.id ?? null;
  const ctx = await fetchSessionPaymentContext(supabase, sessionId);
  if (!ctx) return null;
  const myPlayerId = uid
    ? await fetchMyClaimedPlayerId(supabase, ctx.group_id, uid)
    : null;
  const ids = Array.from(new Set([...payeeIds, ...(myPlayerId ? [myPlayerId] : [])]));
  const rows = await fetchPaymentHandles(supabase, ids);
  return {
    memo: paymentMemo(ctx.group_name, ctx.session_date),
    currency: ctx.currency,
    myPlayerId,
    handles: handlesByPlayer(rows),
  };
}

export function PaymentLinks({ sessionId, settlements, playerNames }: PaymentLinksProps) {
  const [data, setData] = useState<Loaded | null>(null);
  const [version, setVersion] = useState(0);
  const configured = supabaseConfigured();
  const payeeKey = Array.from(new Set(settlements.map((s) => s.to_player_id)))
    .sort()
    .join(",");

  // setState only in the promise callback — never synchronously in the
  // effect body (the M2 lint rule).
  useEffect(() => {
    if (!configured) return;
    let cancelled = false;
    load(sessionId, payeeKey ? payeeKey.split(",") : [])
      .then((loaded) => {
        if (!cancelled) setData(loaded);
      })
      .catch(() => {
        // Links are an extra: on a failed read the list still works.
      });
    return () => {
      cancelled = true;
    };
  }, [configured, sessionId, payeeKey, version]);

  // Nobody owes anybody: nothing to pay, nothing to set up.
  if (!data || settlements.length === 0) return null;

  const myHandles = data.myPlayerId ? data.handles.get(data.myPlayerId) ?? {} : {};
  const owedToMe =
    data.myPlayerId !== null &&
    settlements.some((s) => s.paid_at === null && s.to_player_id === data.myPlayerId);

  return (
    <>
      <PaymentLinksView
        settlements={settlements}
        playerNames={playerNames}
        handles={data.handles}
        memo={data.memo}
        currency={data.currency}
        myPlayerId={data.myPlayerId}
      />
      {data.myPlayerId ? (
        <HandleEditor
          // Re-seed the inputs from the server whenever the stored set changes.
          key={JSON.stringify(myHandles)}
          playerId={data.myPlayerId}
          initial={myHandles}
          owedToMe={owedToMe}
          onSaved={() => setVersion((v) => v + 1)}
        />
      ) : null}
    </>
  );
}
