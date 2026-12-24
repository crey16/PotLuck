"use client";

// A group's tournaments (#13): the list of tournament nights, a form to
// open a new one, and the tournament results board. Raw rows come from
// lib/games/queries.ts; the results board is money and comes from the API
// (api/games_tournaments.py), recomputed there from raw rows every time.
//
// The results board is its own board. It never appears on, or feeds, the
// cash leaderboard on the group page, and cash nights never appear here.

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { loadSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import {
  fetchGroup,
  fetchGroupPlayers,
  fetchGroupTournaments,
  fetchTournamentEntrants,
  fetchTournamentPayouts,
} from "@/lib/games/queries";
import { GamesApiError } from "@/lib/games/api";
import { parseDollarsToCents } from "@/lib/games/money";
import {
  MAX_BUYIN_CENTS,
  createTournament,
  fetchTournamentBoard,
  type TournamentBoard,
  type TournamentEntrantRecord,
  type TournamentPayoutRecord,
  type TournamentRecord,
} from "@/lib/games/tournaments";
import type { GroupPlayerRecord, GroupRecord } from "@/lib/games/types";
import { TournamentBoardTable, TournamentList } from "./TournamentViews";

type Tab = "nights" | "results";
type LoadState = "loading" | "ready" | "missing" | "error";

function todayIso(): string {
  const d = new Date();
  const month = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${month}-${day}`;
}

export function TournamentsShell({ groupId }: { groupId: string }) {
  const router = useRouter();
  const [state, setState] = useState<LoadState>("loading");
  const [tab, setTab] = useState<Tab>("nights");
  const [group, setGroup] = useState<GroupRecord | null>(null);
  const [players, setPlayers] = useState<GroupPlayerRecord[]>([]);
  const [tournaments, setTournaments] = useState<TournamentRecord[]>([]);
  const [entrants, setEntrants] = useState<TournamentEntrantRecord[]>([]);
  const [payouts, setPayouts] = useState<TournamentPayoutRecord[]>([]);
  const [board, setBoard] = useState<TournamentBoard | null>(null);
  const [boardError, setBoardError] = useState(false);

  // New-tournament form.
  const [creating, setCreating] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [title, setTitle] = useState("");
  const [date, setDate] = useState(todayIso);
  const [buyin, setBuyin] = useState("");
  const [hasAddon, setHasAddon] = useState(false);
  const [addon, setAddon] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const configured = supabaseConfigured();

  // setState only in .then/.catch callbacks (the M2 lint rule).
  useEffect(() => {
    if (!configured) return;
    void loadSupabaseClient()
      .then(async (supabase) => {
        const g = await fetchGroup(supabase, groupId);
        if (!g) return null;
        const [playerRows, tournamentRows] = await Promise.all([
          fetchGroupPlayers(supabase, groupId),
          fetchGroupTournaments(supabase, groupId),
        ]);
        const ids = tournamentRows.map((t) => t.id);
        const [entrantRows, payoutRows] = await Promise.all([
          fetchTournamentEntrants(supabase, ids),
          fetchTournamentPayouts(supabase, ids),
        ]);
        return { g, playerRows, tournamentRows, entrantRows, payoutRows };
      })
      .then((loaded) => {
        if (!loaded) {
          setState("missing");
          return;
        }
        setGroup(loaded.g);
        setPlayers(loaded.playerRows);
        setTournaments(loaded.tournamentRows);
        setEntrants(loaded.entrantRows);
        setPayouts(loaded.payoutRows);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, [configured, groupId]);

  const playerNames = useMemo(
    () => new Map(players.map((p) => [p.id, p.display_name])),
    [players]
  );
  const fieldSize = useMemo(() => {
    const m = new Map<string, number>();
    for (const e of entrants) m.set(e.tournament_id, (m.get(e.tournament_id) ?? 0) + 1);
    return m;
  }, [entrants]);
  const winners = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of payouts) {
      if (p.place === 1) m.set(p.tournament_id, playerNames.get(p.player_id) ?? "Unknown");
    }
    return m;
  }, [payouts, playerNames]);

  if (!configured)
    return <p className="text-dim">Supabase is not configured — no groups without accounts.</p>;
  if (state === "loading") return <p className="text-dim">Loading…</p>;
  if (state === "missing")
    return <p className="text-dim">This group doesn’t exist, or you’re not in it.</p>;
  if (state === "error" || !group)
    return <p className="text-dim">Couldn’t load tournaments. Refresh to retry.</p>;

  function openResults() {
    setTab("results");
    if (board !== null) return;
    setBoardError(false);
    fetchTournamentBoard(groupId)
      .then(setBoard)
      .catch(() => setBoardError(true));
  }

  async function onCreate() {
    if (busy) return;
    const buyinCents = parseDollarsToCents(buyin);
    if (buyinCents === null || buyinCents < 1 || buyinCents > MAX_BUYIN_CENTS) {
      setError("Enter the buy-in in dollars, e.g. 20.");
      return;
    }
    let addonCents: number | null = null;
    if (hasAddon) {
      addonCents = parseDollarsToCents(addon);
      if (addonCents === null || addonCents < 1 || addonCents > MAX_BUYIN_CENTS) {
        setError("Enter the add-on price in dollars, or turn the add-on off.");
        return;
      }
    }
    if (picked.size === 0) {
      setError("Pick who’s playing.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await createTournament(groupId, {
        tournament_date: date,
        buyin_cents: buyinCents,
        addon_cents: addonCents,
        player_ids: [...picked],
        name: title.trim() || null,
      });
      router.push(`/games/${groupId}/tournaments/${created.id}`);
    } catch (e) {
      setError(e instanceof GamesApiError ? e.message : "Something went wrong.");
      setBusy(false);
    }
  }

  return (
    <div style={{ display: "grid", gap: "var(--space-4)" }}>
      <div className="section-head" style={{ marginBottom: 0 }}>
        <Link href={`/games/${groupId}`} className="text-dim tourn-back">
          ← {group.name}
        </Link>
        <h1 style={{ fontSize: 34, lineHeight: 1 }}>Tournaments</h1>
        <span className="lede">
          Buy-ins, re-entries, finishing places and payouts. Separate from the cash board.
        </span>
      </div>

      {!creating ? (
        <button className="btn btn-primary btn-block" onClick={() => setCreating(true)}>
          New tournament
        </button>
      ) : (
        <div className="blueprint tourn-panel">
          <strong>New tournament</strong>
          <div className="tourn-form-grid">
            <label className="tourn-field">
              <span className="tourn-label">Date</span>
              <input className="input" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </label>
            <label className="tourn-field">
              <span className="tourn-label">Name (optional)</span>
              <input
                className="input"
                placeholder="Friday freezeout"
                maxLength={80}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>
            <label className="tourn-field">
              <span className="tourn-label">Buy-in ($) — re-entries cost the same</span>
              <input
                className="input"
                inputMode="decimal"
                placeholder="20"
                value={buyin}
                onChange={(e) => setBuyin(e.target.value)}
              />
            </label>
            <div className="tourn-field">
              <label className="tourn-check">
                <input type="checkbox" checked={hasAddon} onChange={(e) => setHasAddon(e.target.checked)} />
                Add-on
              </label>
              {hasAddon ? (
                <input
                  className="input"
                  inputMode="decimal"
                  aria-label="Add-on price in dollars"
                  placeholder="10"
                  value={addon}
                  onChange={(e) => setAddon(e.target.value)}
                />
              ) : null}
            </div>
          </div>
          <span className="tourn-label">Who’s playing?</span>
          <div className="tourn-chips">
            {players.map((p) => {
              const on = picked.has(p.id);
              return (
                <button
                  key={p.id}
                  className={on ? "btn btn-primary" : "btn btn-ghost"}
                  aria-pressed={on}
                  onClick={() => {
                    const next = new Set(picked);
                    if (on) next.delete(p.id);
                    else next.add(p.id);
                    setPicked(next);
                  }}
                >
                  {p.display_name}
                </button>
              );
            })}
          </div>
          {error ? <p className="tourn-error" role="alert">{error}</p> : null}
          <div className="tourn-actions">
            <button className="btn btn-primary" disabled={busy} onClick={() => void onCreate()}>
              Open tournament ({picked.size})
            </button>
            <button className="btn btn-ghost" onClick={() => setCreating(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      <div style={{ display: "flex", gap: 2 }}>
        <button
          className={`btn btn-caps ${tab === "nights" ? "btn-primary" : "btn-secondary"}`}
          aria-pressed={tab === "nights"}
          onClick={() => setTab("nights")}
        >
          Tournaments
        </button>
        <button
          className={`btn btn-caps ${tab === "results" ? "btn-primary" : "btn-secondary"}`}
          aria-pressed={tab === "results"}
          onClick={openResults}
        >
          Results
        </button>
      </div>

      {tab === "nights" ? (
        <TournamentList
          groupId={groupId}
          tournaments={tournaments}
          fieldSize={fieldSize}
          winners={winners}
        />
      ) : boardError ? (
        <p className="text-dim">Couldn’t load results. Refresh to retry.</p>
      ) : (
        <TournamentBoardTable board={board} playerNames={playerNames} />
      )}
    </div>
  );
}
