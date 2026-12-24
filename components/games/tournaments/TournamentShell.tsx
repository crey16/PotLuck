"use client";

// One tournament night (#13): the field with re-entries and add-ons while
// it runs, then the result — finishing places and the payouts the bank owes.
//
// Raw rows (tournament, payouts, roster, membership) come direct from
// Supabase via lib/games/queries.ts. Every amount — the pool, each player's
// paid-in and profit, each payout — was computed by api/games_tournaments.py;
// this component formats it. Any member records the field; owners and
// admins record the result, reopen, void and remove entrants.

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import {
  fetchGroupMembers,
  fetchGroupPlayers,
  fetchTournament,
  fetchTournamentPayouts,
} from "@/lib/games/queries";
import { formatCents } from "@/lib/games/money";
import {
  addEntrant,
  fetchTournamentSummary,
  finishTournament,
  markPayoutPaid,
  payoutErrorMessage,
  removeEntrant,
  reopenTournament,
  setEntrantCounts,
  tournamentTitle,
  voidTournament,
  type TournamentPayoutRecord,
  type TournamentRecord,
  type TournamentSummary,
} from "@/lib/games/tournaments";
import type { GroupMemberRecord, GroupPlayerRecord } from "@/lib/games/types";
import { FinishPanel } from "./FinishPanel";
import { EntrantsPanel, PayoutList, StatusTag, buyinLabel } from "./TournamentViews";

type LoadState = "loading" | "ready" | "missing" | "error";

interface Loaded {
  uid: string | null;
  tournament: TournamentRecord;
  members: GroupMemberRecord[];
  players: GroupPlayerRecord[];
  payouts: TournamentPayoutRecord[];
  summary: TournamentSummary;
}

export function TournamentShell({
  groupId,
  tournamentId,
}: {
  groupId: string;
  tournamentId: string;
}) {
  const [state, setState] = useState<LoadState>("loading");
  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);

  const configured = supabaseConfigured();

  function load(): Promise<Loaded | null> {
    return loadSupabaseClient().then(async (supabase) => {
      const {
        data: { session },
      } = await supabase.auth.getSession();
      const tournament = await fetchTournament(supabase, tournamentId);
      // RLS hides other groups' tournaments; a mismatched URL is the same.
      if (!tournament || tournament.group_id !== groupId) return null;
      const [members, players, payouts, summary] = await Promise.all([
        fetchGroupMembers(supabase, groupId),
        fetchGroupPlayers(supabase, groupId),
        fetchTournamentPayouts(supabase, [tournamentId]),
        fetchTournamentSummary(tournamentId),
      ]);
      return { uid: session?.user?.id ?? null, tournament, members, players, payouts, summary };
    });
  }

  function apply(loaded: Loaded | null) {
    if (!loaded) {
      setState("missing");
      return;
    }
    setData(loaded);
    setState("ready");
  }

  useEffect(() => {
    if (!configured) return;
    void load()
      .then(apply)
      .catch(() => setState("error"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [configured, groupId, tournamentId]);

  const playerNames = useMemo(
    () => new Map((data?.players ?? []).map((p) => [p.id, p.display_name])),
    [data]
  );

  if (!configured)
    return <p className="text-dim">Supabase is not configured — no groups without accounts.</p>;
  if (state === "loading") return <p className="text-dim">Loading…</p>;
  if (state === "missing")
    return <p className="text-dim">This tournament doesn’t exist, or you’re not in its group.</p>;
  if (state === "error" || !data)
    return <p className="text-dim">Couldn’t load the tournament. Refresh to retry.</p>;

  const { tournament, summary, payouts, players, members, uid } = data;
  const role = members.find((m) => m.user_id === uid)?.role ?? null;
  const manager = role === "owner" || role === "admin";
  const open = tournament.status === "open";
  const entered = new Set(summary.entrants.map((e) => e.player_id));
  const notEntered = players.filter((p) => !entered.has(p.id));

  async function act(action: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    setError(null);
    try {
      await action();
      apply(await load());
      return true;
    } catch (e) {
      setError(payoutErrorMessage(e));
      return false;
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ display: "grid", gap: "var(--space-4)" }}>
      <div className="section-head" style={{ marginBottom: 0 }}>
        <Link href={`/games/${groupId}/tournaments`} className="text-dim tourn-back">
          ← Tournaments
        </Link>
        <h1 style={{ fontSize: 34, lineHeight: 1 }}>{tournamentTitle(tournament)}</h1>
        <span className="lede tourn-head-meta">
          <StatusTag status={tournament.status} /> {tournament.tournament_date} · {buyinLabel(tournament)}
        </span>
      </div>

      <div className="tourn-stats">
        <div className="blueprint tourn-stat">
          <span className="tourn-label">Prize pool</span>
          <span className="tourn-stat-value">{formatCents(summary.prize_pool_cents)}</span>
        </div>
        <div className="blueprint tourn-stat">
          <span className="tourn-label">Players</span>
          <span className="tourn-stat-value">{summary.entrants.length}</span>
        </div>
        <div className="blueprint tourn-stat">
          <span className="tourn-label">Entries</span>
          <span className="tourn-stat-value">{summary.entries}</span>
        </div>
      </div>

      {error ? <p className="tourn-error" role="alert">{error}</p> : null}

      {tournament.status === "finished" ? (
        <PayoutList
          payouts={payouts}
          playerNames={playerNames}
          busy={busy}
          onTogglePaid={(id, paid) => void act(() => markPayoutPaid(id, paid))}
        />
      ) : null}

      <div className="tourn-panel-head">
        <h2>{tournament.status === "finished" ? "Results" : "Field"}</h2>
      </div>
      <EntrantsPanel
        tournament={tournament}
        summary={summary}
        playerNames={playerNames}
        canRemove={manager}
        busy={busy}
        onCounts={(pid, counts) => void act(() => setEntrantCounts(tournamentId, pid, counts))}
        onRemove={(pid) => void act(() => removeEntrant(tournamentId, pid))}
      />

      {open && notEntered.length > 0 ? (
        adding ? (
          <div className="blueprint tourn-panel">
            <span className="tourn-label">Add a late entrant</span>
            <div className="tourn-chips">
              {notEntered.map((p) => (
                <button
                  key={p.id}
                  className="btn btn-ghost"
                  disabled={busy}
                  onClick={() => void act(() => addEntrant(tournamentId, p.id)).then((ok) => ok && setAdding(false))}
                >
                  + {p.display_name}
                </button>
              ))}
            </div>
            <div className="tourn-actions">
              <button className="btn btn-ghost" onClick={() => setAdding(false)}>
                Done
              </button>
            </div>
          </div>
        ) : (
          <button className="btn btn-secondary" onClick={() => setAdding(true)}>
            + Late entrant
          </button>
        )
      ) : null}

      {open && manager ? (
        <FinishPanel
          key={summary.entrants.length}
          tournamentId={tournamentId}
          summary={summary}
          playerNames={playerNames}
          busy={busy}
          onFinish={(input) => act(() => finishTournament(tournamentId, input))}
        />
      ) : null}
      {open && !manager ? (
        <p className="text-dim tourn-note">An owner or admin records the finishing places and payouts.</p>
      ) : null}

      {manager && tournament.status !== "void" ? (
        <div className="tourn-actions">
          {tournament.status === "finished" ? (
            <button className="btn btn-ghost" disabled={busy} onClick={() => void act(() => reopenTournament(tournamentId))}>
              Reopen to correct
            </button>
          ) : (
            <button className="btn btn-ghost tourn-remove" disabled={busy} onClick={() => {
                if (window.confirm("Void this tournament? It drops out of the results board.")) {
                  void act(() => voidTournament(tournamentId));
                }
              }}>
              Void tournament
            </button>
          )}
        </div>
      ) : null}
    </div>
  );
}
