"use client";

// Presentational pieces of the tournament pages (#13): props in, markup
// out, no data loading — so lib/games/tournaments.test.ts can render them.
//
// Every amount shown here arrived as cents from api/games_tournaments.py
// (the summary, the payout rows, the leaderboard). These components format
// money; they never add, split or round it.

import Link from "next/link";
import { formatCents } from "@/lib/games/money";
import {
  STATUS_LABEL,
  bpToPercentLabel,
  ordinal,
  tournamentTitle,
  type TournamentBoard,
  type TournamentPayoutRecord,
  type TournamentRecord,
  type TournamentSummary,
} from "@/lib/games/tournaments";

function name(names: Map<string, string>, id: string): string {
  return names.get(id) ?? "Unknown";
}

function signed(cents: number): string {
  return formatCents(cents, true);
}

function moneyClass(cents: number): string {
  return cents > 0 ? "tourn-money tourn-up" : cents < 0 ? "tourn-money tourn-down" : "tourn-money";
}

export function buyinLabel(t: Pick<TournamentRecord, "buyin_cents" | "addon_cents">): string {
  return t.addon_cents === null
    ? `${formatCents(t.buyin_cents)} buy-in`
    : `${formatCents(t.buyin_cents)} buy-in · ${formatCents(t.addon_cents)} add-on`;
}

export function StatusTag({ status }: { status: TournamentRecord["status"] }) {
  const cls =
    status === "open" ? "tag tag-accent" : status === "void" ? "tag tag-neutral" : "tag tag-outline";
  return <span className={cls}>{STATUS_LABEL[status].toUpperCase()}</span>;
}

/* ------------------------------------------------------------------ list */

export interface TournamentListProps {
  groupId: string;
  tournaments: TournamentRecord[];
  /** Players entered, per tournament id. */
  fieldSize: Map<string, number>;
  /** Winner's name, per finished tournament id. */
  winners: Map<string, string>;
}

export function TournamentList({ groupId, tournaments, fieldSize, winners }: TournamentListProps) {
  if (tournaments.length === 0) {
    return (
      <p className="text-dim" style={{ margin: 0 }}>
        No tournaments yet.
      </p>
    );
  }
  return (
    <div className="blueprint tourn-list">
      {tournaments.map((t) => {
        const n = fieldSize.get(t.id) ?? 0;
        const winner = winners.get(t.id);
        return (
          <Link key={t.id} href={`/games/${groupId}/tournaments/${t.id}`} className="tourn-row">
            <span className="tourn-row-main">
              <span className="tourn-row-title">{tournamentTitle(t)}</span>
              <span className="text-dim tourn-row-meta">
                {t.tournament_date} · {n} player{n === 1 ? "" : "s"} · {buyinLabel(t)}
              </span>
            </span>
            <span className="tourn-row-side">
              {t.status === "finished" && winner ? (
                <span className="tourn-row-winner">1st {winner}</span>
              ) : (
                <StatusTag status={t.status} />
              )}
            </span>
          </Link>
        );
      })}
    </div>
  );
}

/* --------------------------------------------------------- results board */

export function TournamentBoardTable({
  board,
  playerNames,
}: {
  board: TournamentBoard | null;
  playerNames: Map<string, string>;
}) {
  if (board === null) return <p className="text-dim" style={{ margin: 0 }}>Loading results…</p>;
  if (board.rows.length === 0) {
    return (
      <p className="text-dim" style={{ margin: 0 }}>
        The results board fills in once a tournament is finished.
      </p>
    );
  }
  return (
    <div style={{ display: "grid", gap: "var(--space-2)" }}>
      <p className="text-dim tourn-note">
        Tournament results only, from {board.tournaments} finished tournament
        {board.tournaments === 1 ? "" : "s"}. Cash nights are on the group’s board and are never
        mixed in.
      </p>
      <div className="blueprint tourn-list">
        {board.rows.map((row, i) => (
          <div key={row.player_id} className="tourn-board-row">
            <span className="text-dim tourn-rank">{i + 1}</span>
            <span className="tourn-row-main">
              <span className="tourn-row-title">{name(playerNames, row.player_id)}</span>
              <span className="text-dim tourn-row-meta">
                {row.tournaments} played · {row.itm} ITM · {row.wins} win{row.wins === 1 ? "" : "s"}
                {row.best_finish !== null ? ` · best ${ordinal(row.best_finish)}` : ""}
              </span>
            </span>
            <span className={moneyClass(row.profit_cents)}>{signed(row.profit_cents)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------- entrants */

export interface EntrantsPanelProps {
  tournament: Pick<TournamentRecord, "status" | "addon_cents">;
  summary: TournamentSummary;
  playerNames: Map<string, string>;
  canRemove: boolean;
  busy: boolean;
  onCounts: (playerId: string, counts: { reentries: number; addons: number }) => void;
  onRemove: (playerId: string) => void;
}

export function EntrantsPanel({
  tournament,
  summary,
  playerNames,
  canRemove,
  busy,
  onCounts,
  onRemove,
}: EntrantsPanelProps) {
  const open = tournament.status === "open";
  const finished = tournament.status === "finished";
  return (
    <div className="blueprint tourn-list">
      {summary.entrants.map((e) => (
        <div key={e.player_id} className="tourn-entrant">
          <div className="tourn-entrant-line">
            <span className="tourn-row-main">
              <span className="tourn-row-title">
                {e.finish_place !== null ? (
                  <span className="tourn-place">{ordinal(e.finish_place)}</span>
                ) : null}
                {name(playerNames, e.player_id)}
              </span>
              <span className="text-dim tourn-row-meta">
                {e.entries} bullet{e.entries === 1 ? "" : "s"}
                {e.addons > 0 ? ` · ${e.addons} add-on${e.addons === 1 ? "" : "s"}` : ""} · in{" "}
                {formatCents(e.paid_in_cents)}
              </span>
            </span>
            {finished && e.profit_cents !== null ? (
              <span className={moneyClass(e.profit_cents)}>{signed(e.profit_cents)}</span>
            ) : null}
          </div>
          {open ? (
            <div className="tourn-actions">
              <button
                className="btn btn-ghost"
                disabled={busy}
                onClick={() => onCounts(e.player_id, { reentries: e.reentries + 1, addons: e.addons })}
              >
                + Re-entry
              </button>
              {e.reentries > 0 ? (
                <button
                  className="btn btn-ghost"
                  disabled={busy}
                  aria-label={`Undo a re-entry for ${name(playerNames, e.player_id)}`}
                  onClick={() => onCounts(e.player_id, { reentries: e.reentries - 1, addons: e.addons })}
                >
                  − Re-entry
                </button>
              ) : null}
              {tournament.addon_cents !== null ? (
                <>
                  <button
                    className="btn btn-ghost"
                    disabled={busy}
                    onClick={() => onCounts(e.player_id, { reentries: e.reentries, addons: e.addons + 1 })}
                  >
                    + Add-on
                  </button>
                  {e.addons > 0 ? (
                    <button
                      className="btn btn-ghost"
                      disabled={busy}
                      aria-label={`Undo an add-on for ${name(playerNames, e.player_id)}`}
                      onClick={() => onCounts(e.player_id, { reentries: e.reentries, addons: e.addons - 1 })}
                    >
                      − Add-on
                    </button>
                  ) : null}
                </>
              ) : null}
              {canRemove ? (
                <button className="btn btn-ghost tourn-remove" disabled={busy} onClick={() => onRemove(e.player_id)}>
                  Remove
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

/* --------------------------------------------------------------- payouts */

export interface PayoutListProps {
  payouts: TournamentPayoutRecord[];
  playerNames: Map<string, string>;
  busy: boolean;
  onTogglePaid: (payoutId: number, paid: boolean) => void;
}

/** What the bank — whoever held the buy-ins — owes each finisher. */
export function PayoutList({ payouts, playerNames, busy, onTogglePaid }: PayoutListProps) {
  const unpaid = payouts.filter((p) => p.paid_at === null).length;
  return (
    <div className="blueprint tourn-panel">
      <div className="tourn-panel-head">
        <h2>Payouts</h2>
        <span className="text-dim tourn-row-meta">
          {unpaid === 0 ? "all paid" : `${unpaid} to pay`}
        </span>
      </div>
      <p className="text-dim tourn-note">
        Paid out of the prize pool by whoever held the buy-ins. Nobody owes anyone else.
      </p>
      <ul className="tourn-payouts">
        {payouts.map((p) => (
          <li key={p.id} className="tourn-payout">
            <span className="tourn-row-main">
              <span className="tourn-row-title">
                <span className="tourn-place">{ordinal(p.place)}</span>
                {name(playerNames, p.player_id)}
              </span>
              {p.share_bp !== null ? (
                <span className="text-dim tourn-row-meta">{bpToPercentLabel(p.share_bp)} of the pool</span>
              ) : null}
            </span>
            <span className="tourn-money">{formatCents(p.amount_cents)}</span>
            <label className="tourn-paid">
              <input
                type="checkbox"
                checked={p.paid_at !== null}
                disabled={busy}
                onChange={(ev) => onTogglePaid(p.id, ev.target.checked)}
              />
              paid
            </label>
          </li>
        ))}
      </ul>
    </div>
  );
}
