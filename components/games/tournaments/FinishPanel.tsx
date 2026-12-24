"use client";

// Recording a tournament's result (#13): the payout structure — places and
// percentages or fixed amounts — and who finished in each paid place.
//
// The form never computes a payout. "Preview" asks the API what the
// structure pays against the current pool; "Finish" sends the same body
// and the API re-derives everything, refusing anything that does not pay
// out the pool to the cent. A chop is entered as fixed amounts.

import { useState } from "react";
import { formatCents } from "@/lib/games/money";
import {
  bpToPercentLabel,
  buildFinishInput,
  ordinal,
  parsePercentToBp,
  parseStructureValues,
  payoutErrorMessage,
  previewPayouts,
  suggestedPercents,
  totalBp,
  type PayoutMode,
  type PayoutPreview,
  type PlaceRow,
  type TournamentSummary,
} from "@/lib/games/tournaments";

export interface FinishPanelProps {
  tournamentId: string;
  summary: TournamentSummary;
  playerNames: Map<string, string>;
  busy: boolean;
  onFinish: (input: {
    mode: PayoutMode;
    values: number[];
    places: { player_id: string; place: number }[];
  }) => Promise<boolean>;
}

function initialRows(entrants: number): PlaceRow[] {
  return suggestedPercents(entrants).map((bp) => ({
    value: bpToPercentLabel(bp).replace("%", ""),
    playerId: "",
  }));
}

export function FinishPanel({ tournamentId, summary, playerNames, busy, onFinish }: FinishPanelProps) {
  const field = summary.entrants.length;
  const [mode, setMode] = useState<PayoutMode>("percent");
  const [rows, setRows] = useState<PlaceRow[]>(() => initialRows(field));
  const [preview, setPreview] = useState<PayoutPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);

  function update(next: PlaceRow[]) {
    setRows(next);
    setPreview(null);
    setError(null);
  }

  function switchMode(next: PayoutMode) {
    if (next === mode) return;
    setMode(next);
    update(rows.map((r) => ({ ...r, value: "" })));
  }

  const percentTotal =
    mode === "percent" ? totalBp(rows.map((r) => parsePercentToBp(r.value))) : null;

  async function onPreview() {
    const built = parseStructureValues(mode, rows);
    if (!built.ok) {
      setError(built.error);
      return;
    }
    setChecking(true);
    setError(null);
    try {
      setPreview(await previewPayouts(tournamentId, { mode, values: built.values }));
    } catch (e) {
      setError(payoutErrorMessage(e));
    } finally {
      setChecking(false);
    }
  }

  async function onSubmit() {
    const built = buildFinishInput(mode, rows);
    if (!built.ok) {
      setError(built.error);
      return;
    }
    setError(null);
    await onFinish({ mode, values: built.values, places: built.places });
  }

  return (
    <div className="blueprint tourn-panel">
      <div className="tourn-panel-head">
        <h2>Record the result</h2>
        <span className="text-dim tourn-row-meta">pool {formatCents(summary.prize_pool_cents)}</span>
      </div>

      <div className="tourn-seg" role="group" aria-label="Payout structure">
        {(
          [
            ["percent", "Percentages"],
            ["amount", "Fixed amounts"],
          ] as [PayoutMode, string][]
        ).map(([key, label]) => (
          <button
            key={key}
            className={`btn btn-caps ${mode === key ? "btn-primary" : "btn-secondary"}`}
            aria-pressed={mode === key}
            onClick={() => switchMode(key)}
          >
            {label}
          </button>
        ))}
      </div>

      <ol className="tourn-places">
        {rows.map((row, i) => {
          const taken = new Set(rows.filter((_, j) => j !== i).map((r) => r.playerId));
          return (
            <li key={i} className="tourn-place-row">
              <span className="tourn-place">{ordinal(i + 1)}</span>
              <select
                className="input tourn-place-player"
                aria-label={`Who finished ${ordinal(i + 1)}`}
                value={row.playerId}
                onChange={(e) =>
                  update(rows.map((r, j) => (j === i ? { ...r, playerId: e.target.value } : r)))
                }
              >
                <option value="">Who finished {ordinal(i + 1)}?</option>
                {summary.entrants
                  .filter((e) => !taken.has(e.player_id))
                  .map((e) => (
                    <option key={e.player_id} value={e.player_id}>
                      {playerNames.get(e.player_id) ?? "Unknown"}
                    </option>
                  ))}
              </select>
              <span className="tourn-place-value">
                {mode === "amount" ? <span className="text-dim">$</span> : null}
                <input
                  className="input"
                  inputMode="decimal"
                  aria-label={`${ordinal(i + 1)} ${mode === "percent" ? "percentage" : "amount"}`}
                  placeholder={mode === "percent" ? "50" : "0.00"}
                  value={row.value}
                  onChange={(e) =>
                    update(rows.map((r, j) => (j === i ? { ...r, value: e.target.value } : r)))
                  }
                />
                {mode === "percent" ? <span className="text-dim">%</span> : null}
              </span>
              {preview?.payouts[i] ? (
                <span className="tourn-money tourn-place-amount">
                  {formatCents(preview.payouts[i].amount_cents)}
                </span>
              ) : null}
            </li>
          );
        })}
      </ol>

      <div className="tourn-actions">
        <button
          className="btn btn-ghost"
          disabled={rows.length >= field}
          onClick={() => update([...rows, { value: "", playerId: "" }])}
        >
          + Paid place
        </button>
        <button
          className="btn btn-ghost"
          disabled={rows.length <= 1}
          onClick={() => update(rows.slice(0, -1))}
        >
          − Paid place
        </button>
        {percentTotal !== null ? (
          <span className={percentTotal === 10000 ? "text-dim tourn-row-meta" : "tourn-warn"}>
            total {bpToPercentLabel(percentTotal)}
          </span>
        ) : null}
      </div>

      <p className="text-dim tourn-note">
        Leftover cents from a percentage split go to the top places, one each. A chop is entered as
        fixed amounts; two players can’t share a place.
      </p>

      {error ? <p className="tourn-error" role="alert">{error}</p> : null}

      <div className="tourn-actions">
        <button className="btn btn-secondary" disabled={busy || checking} onClick={() => void onPreview()}>
          {checking ? "Checking…" : "Preview payouts"}
        </button>
        <button className="btn btn-primary" disabled={busy} onClick={() => void onSubmit()}>
          Finish tournament
        </button>
      </div>
    </div>
  );
}
