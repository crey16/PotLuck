"use client";

// Ledger disputes on a session (#12). Any member flags an entry as wrong
// with a short reason; an owner/admin rules on it (upheld / rejected), or the
// member who raised it withdraws it. Mounted at the end of SessionShell.
//
// A dispute never edits the ledger. Upholding means the entry was already
// corrected through the existing void / re-enter flow in the entry log, and
// the ruling links to the corrected entry. Settle-up does not wait for open
// disputes (api/games_disputes.py explains why) — this panel says so instead.
//
// SessionShell's entry rows are not ours to edit, so the per-entry flag
// affordance is an entry picker inside this panel.

import { useEffect, useState } from "react";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import {
  fetchDisputeResolutions,
  fetchGroupMembers,
  fetchGroupPlayers,
  fetchSessionDisputes,
  fetchSessionEntries,
  fetchSessionStatus,
} from "@/lib/games/queries";
import { GamesApiError } from "@/lib/games/api";
import {
  NOTE_MAX,
  OUTCOME_LABEL,
  REASON_MAX,
  canResolve,
  cleanText,
  disputableEntries,
  joinDisputes,
  memberName,
  openCount,
  raiseDispute,
  reasonError,
  replacementCandidates,
  resolveDispute,
  type DisputeOutcome,
  type DisputeView,
} from "@/lib/games/disputes";
import { formatCents } from "@/lib/games/money";
import type {
  GroupPlayerRecord,
  GroupRole,
  SessionEntryRecord,
  SessionStatus,
} from "@/lib/games/types";

export type DisputesProps = {
  groupId: string;
  sessionId: string;
  /** Changes after every SessionShell reload; a change refetches the panel. */
  version?: number;
  /** Called after a write so the session reloads from the source of truth. */
  onChanged: () => Promise<void>;
};

const KIND_LABEL: Record<SessionEntryRecord["kind"], string> = {
  buyin: "buy-in",
  rebuy: "rebuy",
  addon: "add-on",
  cashout: "cash-out",
};

function entryLabel(e: SessionEntryRecord | undefined, players: GroupPlayerRecord[]): string {
  if (!e) return "an entry";
  const name = players.find((p) => p.id === e.player_id)?.display_name ?? "?";
  const time = new Date(e.occurred_at).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  });
  return `${name} · ${KIND_LABEL[e.kind]} · ${formatCents(e.amount_cents)} · ${time}`;
}

/* ------------------------------------------------------------ container */

type Loaded = {
  myId: string | null;
  myRole: GroupRole | null;
  status: SessionStatus;
  entries: SessionEntryRecord[];
  players: GroupPlayerRecord[];
  disputes: DisputeView[];
};

export function Disputes({ groupId, sessionId, version, onChanged }: DisputesProps) {
  const [data, setData] = useState<Loaded | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const configured = supabaseConfigured();

  // setState only in .then callbacks, never synchronously in the effect.
  function reload(): Promise<void> {
    return loadSupabaseClient()
      .then(async (supabase) => {
        const {
          data: { session },
        } = await supabase.auth.getSession();
        const uid = session?.user?.id ?? null;
        const [status, members, players, entries, disputes] = await Promise.all([
          fetchSessionStatus(supabase, sessionId),
          fetchGroupMembers(supabase, groupId),
          fetchGroupPlayers(supabase, groupId),
          fetchSessionEntries(supabase, [sessionId]),
          fetchSessionDisputes(supabase, sessionId),
        ]);
        const resolutions = await fetchDisputeResolutions(
          supabase,
          disputes.map((d) => d.id)
        );
        return { uid, status, members, players, entries, disputes, resolutions };
      })
      .then((r) => {
        if (!r.status) {
          setData(null);
          return;
        }
        setData({
          myId: r.uid,
          myRole: r.members.find((m) => m.user_id === r.uid)?.role ?? null,
          status: r.status,
          entries: r.entries,
          players: r.players,
          disputes: joinDisputes(r.disputes, r.resolutions),
        });
      })
      .catch(() => setError("Couldn’t load disputes. Refresh to retry."));
  }

  useEffect(() => {
    if (!configured) return;
    void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [configured, groupId, sessionId, version]);

  async function write(action: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    setError(null);
    try {
      await action();
      await Promise.all([reload(), onChanged()]);
      return true;
    } catch (e) {
      setError(e instanceof GamesApiError ? e.message : "Something went wrong.");
      // The entry may have been voided elsewhere meanwhile — show the truth.
      await reload();
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (!configured || !data) return null;
  return (
    <DisputesPanel
      myId={data.myId}
      myRole={data.myRole}
      sessionStatus={data.status}
      entries={data.entries}
      players={data.players}
      disputes={data.disputes}
      busy={busy}
      error={error}
      onRefresh={() => void reload()}
      onRaise={(entryId, reason) => write(() => raiseDispute(entryId, reason))}
      onResolve={(disputeId, input) => write(() => resolveDispute(disputeId, input))}
    />
  );
}

/* --------------------------------------------------------- presentation */

export type DisputesPanelProps = {
  myId: string | null;
  myRole: GroupRole | null;
  sessionStatus: SessionStatus;
  entries: SessionEntryRecord[];
  players: GroupPlayerRecord[];
  disputes: DisputeView[];
  busy: boolean;
  error: string | null;
  /** Re-read entries (e.g. after voiding one in the entry log above). */
  onRefresh?: () => void;
  onRaise: (entryId: number, reason: string) => Promise<boolean>;
  onResolve: (
    disputeId: number,
    input: { outcome: DisputeOutcome; note: string | null; replacement_entry_id: number | null }
  ) => Promise<boolean>;
};

export function DisputesPanel(props: DisputesPanelProps) {
  const { myId, sessionStatus, entries, players, disputes, busy, error, onRaise } = props;
  const [flagging, setFlagging] = useState(false);
  const [entryId, setEntryId] = useState<number | null>(null);
  const [reason, setReason] = useState("");

  const flaggable = sessionStatus === "void" ? [] : disputableEntries(entries, disputes, myId);
  if (disputes.length === 0 && flaggable.length === 0) return null;

  const open = openCount(disputes);
  const chosen = entryId !== null && flaggable.some((e) => e.id === entryId) ? entryId : null;
  const problem = reason ? reasonError(reason) : null;

  return (
    <section className="blueprint disputes" aria-labelledby="disputes-title">
      <div className="disputes-head">
        <h2 id="disputes-title">Disputes</h2>
        {open > 0 ? <span className="tag disputes-tag-open">{open} open</span> : null}
      </div>

      {open > 0 ? (
        <div role="alert" className="disputes-alert">
          <strong>
            {open} open dispute{open === 1 ? "" : "s"} on this ledger.
          </strong>{" "}
          {sessionStatus === "live"
            ? "Settle-up doesn’t wait for disputes — rule on them first, or the disputed amounts are settled as recorded."
            : "This night is settled as recorded. If a dispute is upheld, an owner or admin reopens the session to correct the entry and settle again."}
        </div>
      ) : null}

      {disputes.length === 0 ? (
        <p className="text-dim disputes-empty">
          No disputes. If an entry looks wrong, flag it here — flagging never
          changes the entry itself.
        </p>
      ) : (
        <ul className="disputes-list">
          {disputes.map((d) => (
            <DisputeRow key={d.id} dispute={d} {...props} />
          ))}
        </ul>
      )}

      {flaggable.length > 0 ? (
        flagging ? (
          <form
            className="disputes-form"
            onSubmit={(ev) => {
              ev.preventDefault();
              if (chosen === null || reasonError(reason)) return;
              void onRaise(chosen, cleanText(reason)).then((ok) => {
                if (ok) {
                  setFlagging(false);
                  setEntryId(null);
                  setReason("");
                }
              });
            }}
          >
            <label className="field">
              <span className="disputes-label">Entry</span>
              <select
                className="input"
                value={chosen ?? ""}
                onChange={(ev) => setEntryId(ev.target.value ? Number(ev.target.value) : null)}
              >
                <option value="">Choose the entry that’s wrong…</option>
                {flaggable.map((e) => (
                  <option key={e.id} value={e.id}>
                    {entryLabel(e, players)}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="disputes-label">
                What’s wrong{" "}
                <span className="disputes-count">
                  {cleanText(reason).length}/{REASON_MAX}
                </span>
              </span>
              <textarea
                className="input"
                rows={2}
                maxLength={REASON_MAX + 40}
                placeholder="e.g. I bought in for $40, not $60"
                value={reason}
                onChange={(ev) => setReason(ev.target.value)}
              />
            </label>
            {problem ? <p className="disputes-hint">{problem}</p> : null}
            <div className="disputes-actions">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={busy || chosen === null || reasonError(reason) !== null}
              >
                Flag it
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => setFlagging(false)}>
                Cancel
              </button>
            </div>
          </form>
        ) : (
          <div className="disputes-actions">
            <button className="btn btn-secondary" onClick={() => setFlagging(true)}>
              Flag an entry
            </button>
          </div>
        )
      ) : null}

      {error ? <p className="disputes-error">{error}</p> : null}
    </section>
  );
}

function DisputeRow({
  dispute: d,
  myId,
  myRole,
  sessionStatus,
  entries,
  players,
  busy,
  onRefresh,
  onResolve,
}: DisputesPanelProps & { dispute: DisputeView }) {
  const [ruling, setRuling] = useState<DisputeOutcome | null>(null);
  const [note, setNote] = useState("");
  const [replacement, setReplacement] = useState<number | null>(null);

  const entry = entries.find((e) => e.id === d.entry_id);
  const entryVoided = entry?.voided_at != null;
  const isRaiser = d.raised_by === myId;
  const r = d.resolution;
  const actions: DisputeOutcome[] =
    d.status === "open"
      ? (["upheld", "rejected", "withdrawn"] as const).filter((o) =>
          canResolve({ outcome: o, role: myRole, isRaiser })
        )
      : [];
  const candidates = replacementCandidates(entries, d.entry_id);
  const upholdBlocked = ruling === "upheld" && !entryVoided;

  return (
    <li className={`dispute-row dispute-row--${d.status}`}>
      <div className="dispute-line">
        <span className={entryVoided ? "dispute-entry dispute-entry--voided" : "dispute-entry"}>
          {entryLabel(entry, players)}
          {entryVoided ? " (voided)" : ""}
        </span>
        <span className={`tag dispute-tag dispute-tag--${d.status}`}>{OUTCOME_LABEL[d.status]}</span>
      </div>
      <p className="dispute-reason">“{d.reason}”</p>
      <p className="dispute-meta text-dim">Flagged by {memberName(d.raised_by, players)}</p>

      {r ? (
        <p className="dispute-ruling">
          {r.outcome === "withdrawn"
            ? `Withdrawn by ${memberName(r.resolved_by, players)}`
            : `${OUTCOME_LABEL[r.outcome]} by ${memberName(r.resolved_by, players)}`}
          {r.note ? `: ${r.note}` : ""}
          {r.replacement_entry_id !== null ? (
            <>
              <br />
              <span className="text-dim">
                Corrected entry:{" "}
                {entryLabel(
                  entries.find((e) => e.id === r.replacement_entry_id),
                  players
                )}
              </span>
            </>
          ) : null}
        </p>
      ) : null}

      {actions.length > 0 && ruling === null ? (
        <div className="disputes-actions">
          {actions.map((o) => (
            <button
              key={o}
              className={o === "upheld" ? "btn btn-secondary" : "btn btn-ghost"}
              disabled={busy}
              onClick={() => {
                setRuling(o);
                onRefresh?.();
              }}
            >
              {o === "upheld" ? "Uphold" : o === "rejected" ? "Reject" : "Withdraw"}
            </button>
          ))}
        </div>
      ) : null}

      {ruling !== null ? (
        <div className="disputes-form">
          {ruling === "upheld" ? (
            entryVoided ? (
              <label className="field">
                <span className="disputes-label">Corrected entry (optional)</span>
                <select
                  className="input"
                  value={replacement ?? ""}
                  onChange={(ev) =>
                    setReplacement(ev.target.value ? Number(ev.target.value) : null)
                  }
                >
                  <option value="">None — the entry was simply wrong</option>
                  {candidates.map((e) => (
                    <option key={e.id} value={e.id}>
                      {entryLabel(e, players)}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <p className="disputes-hint">
                Upholding never edits the ledger.{" "}
                {sessionStatus === "live"
                  ? "Void this entry in the entry log and re-enter the right amount first, then uphold and link the correction."
                  : "Reopen the session, void this entry in the entry log and re-enter the right amount, then uphold and link the correction."}
              </p>
            )
          ) : null}
          {ruling !== "withdrawn" ? (
            <label className="field">
              <span className="disputes-label">Note (optional)</span>
              <input
                className="input"
                maxLength={NOTE_MAX + 40}
                value={note}
                onChange={(ev) => setNote(ev.target.value)}
              />
            </label>
          ) : null}
          <div className="disputes-actions">
            <button
              className="btn btn-primary"
              disabled={busy || upholdBlocked || cleanText(note).length > NOTE_MAX}
              onClick={() => {
                void onResolve(d.id, {
                  outcome: ruling,
                  note: cleanText(note) || null,
                  replacement_entry_id: ruling === "upheld" ? replacement : null,
                }).then((ok) => {
                  if (ok) setRuling(null);
                });
              }}
            >
              Confirm {OUTCOME_LABEL[ruling].toLowerCase()}
            </button>
            <button className="btn btn-ghost" onClick={() => setRuling(null)}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}
    </li>
  );
}
