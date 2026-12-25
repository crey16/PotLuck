"use client";

/**
 * The M6 play mode: full hands against the solver, street by street, graded
 * per decision by EV loss — GTO Wizard's practice drill, on PotLuck's data.
 *
 * All game logic lives in lib/play (pure, tested); this component is the
 * session shell: load a scripted instance, walk its timeline, collect the
 * hero's choices, persist server-graded decisions, and keep page stats.
 */
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MoneyStrip } from "@/components/ui/MoneyStrip";
import { OptionButton, type OptionButtonState } from "@/components/ui/OptionButton";
import { WorkTable, WorkRow } from "@/components/ui/FeedbackPanel";
import { ActionBar } from "./ActionBar";
import { CoachNote } from "./CoachNote";
import { HandSummary } from "./HandSummary";
import { PokerTable } from "./PokerTable";
import { PracticeSetup } from "./PracticeSetup";
import { VerdictFlash } from "./VerdictFlash";
import { useHandDirector } from "./useHandDirector";
import { beatsFor, streetBets } from "@/lib/play/beats";
import { actionLabelBb } from "@/lib/play/labels";
import { mulberry32 } from "@/lib/drill/rng";
import { pushSignature } from "@/lib/drill/antirepeat";
import { whoIsAhead, type Card } from "@/lib/poker/engine";
import {
  buildPlayDecisionBody,
  createPlayDecision,
  createPlayHand,
  createPlaySession,
  newPlayClientId,
  updatePlayHand,
  type PlayApiError,
  type PlayDecisionReview,
  type PlayHandSummary,
  type PlaySession,
} from "@/lib/play/api";
import { PLAY_SOLVE_PACK_FINGERPRINT } from "@/lib/play/constants";
import {
  fetchManifest, fetchPreflopPack, fetchSolve, handId, pickHand, pickInstance,
  preflopSignature, PREFLOP_REPEAT_WINDOW, SPOT,
} from "@/lib/play/load";
import { buildHandReview, type ReviewDecision } from "@/lib/play/review";
import { createCoachClient, type CoachExplanation, type ExplainOutcome } from "@/lib/play/coach";
import {
  LIVE_CLIENT_TIMEOUT_MS, createLatestOnlyGate, liveNoteView, maybeRequestLiveNote,
  readCoachLive, shouldRecheckCoach, toggleVisible, writeCoachLive,
  type CoachLiveStatus, type LiveNote, type LiveTarget,
} from "@/lib/play/coachLive";
import {
  DEFAULT_CONFIG, STOPPING_POINT_LABEL, stoppingStreetIndex, type PracticeConfig,
} from "@/lib/play/setup";
import { parseAction } from "@/lib/play/actions";
import { bb, bbLossExact, signedBb } from "@/lib/play/units";
import {
  preflopDecision, preflopVerdict, type PreflopDecision, type PreflopPack,
} from "@/lib/play/preflop";
import {
  awaitingHero, boardFrom, handOver, holeCards, potAfter, timeline, toCallAt,
  truncateAtStop, type HandEvent,
} from "@/lib/play/timeline";
import {
  bbToDollars, isRightVerdict, lossDollars, verdictAt, type Verdict,
} from "@/lib/play/verdict";
import type { PlayInstance, SolveFile, SolveManifest } from "@/lib/play/types";

const VERDICT_WORD: Record<Verdict, string> = {
  correct: "Correct",
  acceptable: "Also fine",
  inaccuracy: "Inaccuracy",
  blunder: "Blunder",
};

const STREET_NAME = ["Flop", "Turn", "River"] as const;

/** Hero's own contribution to the starting pot (BTN open / BB call, 2.5bb). */
const PREFLOP_CONTRIBUTION = 25;

interface LoadedHand {
  solve: SolveFile;
  inst: PlayInstance;
  index: number;
  clientHandId: string;
}

interface DecisionRecord {
  clientDecisionId: string;
  phase: "preflop" | "postflop";
  street: string;
  label: string;
  verdict: Verdict;
  /**
   * Null only where no EV exists. Since M8.7A that is nowhere in a live hand:
   * preflop is graded from solver EVs too. Kept nullable because M8's legacy
   * archive can still surface ungraded rows on reload.
   */
  lossDollars: number | null;
}

interface SessionStats {
  hands: number;
  decisions: number;
  right: number;
  evLost: number;
  blunders: number;
}

const EMPTY_STATS: SessionStats = { hands: 0, decisions: 0, right: 0, evLost: 0, blunders: 0 };

type PersistenceMode = "connecting" | "remote" | "local" | "unavailable";

/** The scripted feed line for a bot action code. */
function botLine(code: string, bot: string): string {
  const info = parseAction(code);
  switch (info.kind) {
    case "check": return `${bot} checks`;
    case "fold": return `${bot} folds`;
    case "call": return `${bot} calls`;
    case "bet": return `${bot} bets ${bb(info.to!)}`;
    case "raise": return `${bot} raises to ${bb(info.to!)}`;
    case "allin": return `${bot} is all-in for ${bb(info.to!)}`;
  }
}

function heroLine(code: string): string {
  const info = parseAction(code);
  switch (info.kind) {
    case "check": return "you check";
    case "fold": return "you fold";
    case "call": return "you call";
    case "bet": return `you bet ${bb(info.to!)}`;
    case "raise": return `you raise to ${bb(info.to!)}`;
    case "allin": return `you're all-in for ${bb(info.to!)}`;
  }
}

export interface PlayShellProps {
  /** Per-request seed from the server component, like DrillShell's. */
  seed: number;
}

export function PlayShell({ seed }: PlayShellProps) {
  // M10A: the session starts at the setup screen, not mid-hand. `started`
  // gates the whole training view — /play used to load srp-btn-bb the instant
  // the page opened, which meant the configuration was never the player's.
  const [config, setConfig] = useState<PracticeConfig>(DEFAULT_CONFIG);
  const [started, setStarted] = useState(false);

  /**
   * M8.7C — how far a hand goes. Derived here, next to the config it comes
   * from, because the deal itself depends on it: a preflop-only session needs
   * a different anti-repeat rule.
   *
   * `stopIndex` is the solve pack's own street numbering — 0 flop, 1 turn,
   * 2 river — with preflop at -1, since preflop sits before all of them.
   */
  const stopIndex = stoppingStreetIndex(config.stoppingPoint);
  const preflopOnly = stopIndex < 0;

  const [manifest, setManifest] = useState<SolveManifest | null>(null);
  const [preflopPack, setPreflopPack] = useState<PreflopPack | null>(null);
  const [hand, setHand] = useState<LoadedHand | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // M8 durable history. Authenticated play waits for the server to create the
  // normalized session/hand before accepting a decision. Signed-out/local dev
  // still works, but is explicitly labelled as local-only.
  const [persistenceMode, setPersistenceMode] = useState<PersistenceMode>("connecting");
  const [remoteSession, setRemoteSession] = useState<PlaySession | null>(null);
  const [remoteHand, setRemoteHand] = useState<PlayHandSummary | null>(null);
  const [persistenceBusy, setPersistenceBusy] = useState<string | null>("Connecting history");
  const [persistenceError, setPersistenceError] = useState<string | null>(null);
  const [sessionAttempt, setSessionAttempt] = useState(0);
  const [handAttempt, setHandAttempt] = useState(0);
  const sessionClientIdRef = useRef<string | null>(null);
  const retryDecisionRef = useRef<(() => Promise<void>) | null>(null);
  const completionAttemptedRef = useRef<string | null>(null);
  // State updates disable the buttons on the next render; this ref also closes
  // the tiny same-tick double-click window before React commits that render.
  const decisionLockRef = useRef(false);

  // Preflop step: null = not answered yet.
  const [preflopChosen, setPreflopChosen] = useState<string | null>(null);
  const [preflopDone, setPreflopDone] = useState(false);

  // Postflop: the hero action indices taken so far. A choice commits on click
  // — there is deliberately no "reviewing" state between the click and the
  // hand continuing, because that pause is what made this feel like a quiz.
  const [chosen, setChosen] = useState<number[]>([]);

  // M10C/M10D replay. `replayFrom` non-null means the player is re-running
  // this hand from a reviewed node. A replay is deliberately NOT persisted
  // and NOT counted in session stats — the runout is already known, so it is
  // practice rather than a measured sample (see HandSummary's REPLAY_NOTE).
  // `originalRef` holds the real attempt so "Back to the original review"
  // restores it exactly; the saved server record is never touched either way.
  const [replayFrom, setReplayFrom] = useState<{ index: number; street: string } | null>(null);
  const originalRef = useRef<
    { chosen: number[]; preflopChosen: string | null; review: DecisionRecord[] } | null
  >(null);

  // The transient verdict, rendered concurrently with the hand rather than
  // queued ahead of it. `nonce` restarts the animation when the same verdict
  // lands twice in a row.
  const [flash, setFlash] = useState<
    { verdict: Verdict; lossSteps: number | null; nonce: number } | null
  >(null);
  const flashSeqRef = useRef(0);

  const [stats, setStats] = useState<SessionStats>(EMPTY_STATS);
  const [review, setReview] = useState<DecisionRecord[]>([]);

  // #60 — live coach notes. A client of its own, separate from #59's review
  // singleton: a 6 s ceiling sized for the live budget, and its own queue.
  // The latest-only gate in front of it sends only the newest decision when
  // play outruns the engine. All decisions about requesting and showing live
  // in lib/play/coachLive.ts; this is glue.
  const [coachLiveClient] = useState(() => createCoachClient({ timeoutMs: LIVE_CLIENT_TIMEOUT_MS }));
  const [liveGate] = useState(() =>
    createLatestOnlyGate<ExplainOutcome>((id) => coachLiveClient.explain(id, "live"))
  );
  const [coachStatus, setCoachStatus] = useState<CoachLiveStatus>("checking");
  const [coachLiveOn, setCoachLiveOn] = useState(false);
  const [liveNote, setLiveNote] = useState<LiveNote<CoachExplanation> | null>(null);
  // Mirrors for the async save closure, so it reads current values without
  // `persistDecision` re-creating on every toggle. Written only where the
  // state is set (handlers and promise callbacks), never during render.
  const coachStatusRef = useRef<CoachLiveStatus>("checking");
  const coachLiveOnRef = useRef(false);
  // When a live explain came back unavailable; null while the coach is fine.
  const coachLostAtRef = useRef<number | null>(null);
  const updateCoachStatus = useCallback((next: CoachLiveStatus) => {
    coachStatusRef.current = next;
    setCoachStatus(next);
  }, []);

  const usedRef = useRef<Set<string>>(new Set());
  // M8.7C: a rolling window of recently dealt (seat, hand class) pairs. Only
  // consulted in preflop-only sessions — in a full-hand session the flop and
  // runout make two AKs hands genuinely different questions, so suppressing
  // the second would narrow practice for no benefit.
  const preflopSeenRef = useRef<string[]>([]);
  const rngRef = useRef(mulberry32(seed));
  const solveCache = useRef<Map<string, SolveFile>>(new Map());
  // Guards "Next hand" while an uncached solve file is in flight: a held
  // Enter key would otherwise fire handleNextHand per key-repeat, inflating
  // the hands counter and burning unseen instances on racing fetches.
  const dealingRef = useRef(false);

  const dealNext = useCallback(
    (m: SolveManifest, wantHero: 0 | 1) => {
      if (dealingRef.current) return;
      dealingRef.current = true;
      // `pickHand` chooses the flop; the hero's seat is a property of the
      // INSTANCE and so can only be honoured once the file is in memory —
      // hence the second pick inside `ready`.
      const pick = pickHand(m, usedRef.current, rngRef.current);
      const cached = solveCache.current.get(pick.flop);
      const ready = (solve: SolveFile) => {
        dealingRef.current = false;
        const index = pickInstance(
          solve,
          usedRef.current,
          wantHero,
          rngRef.current,
          preflopOnly ? new Set(preflopSeenRef.current) : undefined
        );
        usedRef.current.add(handId(pick.flop, index));
        const dealt = solve.instances[index];
        preflopSeenRef.current = pushSignature(
          preflopSeenRef.current,
          preflopSignature(dealt.hero, dealt.hand),
          PREFLOP_REPEAT_WINDOW
        );
        setHand({
          solve,
          inst: solve.instances[index],
          index,
          clientHandId: newPlayClientId(),
        });
        setRemoteHand(null);
        setPersistenceError(null);
        retryDecisionRef.current = null;
        completionAttemptedRef.current = null;
        decisionLockRef.current = false;
        setPreflopChosen(null);
        setPreflopDone(false);
        setChosen([]);
        setFlash(null);
        setReview([]);
        setReplayFrom(null);
        originalRef.current = null;
      };
      if (cached) {
        ready(cached);
        return;
      }
      fetchSolve(pick.flop)
        .then((solve) => {
          solveCache.current.set(pick.flop, solve);
          ready(solve);
        })
        .catch((err) => {
          dealingRef.current = false;
          setLoadError(String(err));
        });
    },
    [preflopOnly]
  );

  // Initial load — network reads cannot happen during render, so this is the
  // same legitimate-effect exception DrillShell's seeding uses.
  //
  // The preflop EV pack is fetched alongside the manifest because preflop is
  // the FIRST decision of every hand: loading it lazily would mean the first
  // hand of a session is dealt before it can be graded. It is one small file
  // for the whole spot, not one per flop.
  useEffect(() => {
    let cancelled = false;
    Promise.all([fetchManifest(), fetchPreflopPack()])
      .then(([m, pack]) => {
        if (cancelled) return;
        setPreflopPack(pack);
        setManifest(m);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [dealNext]);

  // Start one normalized practice session. The client UUID is retained across
  // retries, so a timeout after a successful insert cannot create a duplicate.
  //
  // Deliberately gated on `started`, not run on mount. The session freezes the
  // whole configuration — including M8.7C's stopping point — and the player
  // has not chosen it until they leave the setup screen. Creating the session
  // early would stamp every session "river" and then quietly play something
  // else, which is the mismatch the frozen config exists to make impossible.
  useEffect(() => {
    if (!started || remoteSession) return;
    let cancelled = false;
    if (!sessionClientIdRef.current) sessionClientIdRef.current = newPlayClientId();
    void createPlaySession(sessionClientIdRef.current, config.stoppingPoint)
      .then((session) => {
        if (cancelled) return;
        setRemoteSession(session);
        setPersistenceMode("remote");
        setPersistenceBusy(null);
      })
      .catch((reason: unknown) => {
        if (cancelled) return;
        const error = reason as PlayApiError;
        const message = reason instanceof Error ? reason.message : String(reason);
        setPersistenceBusy(null);
        if (error.status === 401 || message === "Supabase is not configured.") {
          setPersistenceMode("local");
          setPersistenceError(message);
        } else {
          setPersistenceMode("unavailable");
          setPersistenceError(message);
        }
      });
    return () => { cancelled = true; };
  }, [started, remoteSession, sessionAttempt, config.stoppingPoint]);

  // #60 — is the coach up? Only for a signed-in (remote) player; setState
  // happens in the promise callback, never in the effect body. The cookie is
  // read here, in the browser: nothing server-rendered depends on it.
  const remote = persistenceMode === "remote";
  useEffect(() => {
    if (!remote) return;
    let cancelled = false;
    void coachLiveClient.status().then((ok) => {
      if (cancelled) return;
      updateCoachStatus(ok ? "available" : "hidden");
      const on = readCoachLive(document.cookie);
      coachLiveOnRef.current = on;
      setCoachLiveOn(on);
    });
    return () => { cancelled = true; };
  }, [remote, coachLiveClient, updateCoachStatus]);
  // Signed out or local-only: no coach, derived rather than set.
  const effectiveCoachStatus: CoachLiveStatus = remote ? coachStatus : "hidden";

  // Link every dealt scripted instance to its durable hand row before the
  // player can act. The same client UUID is reused when the user retries.
  useEffect(() => {
    if (persistenceMode !== "remote" || !remoteSession || !hand) return;
    if (remoteHand?.client_hand_id === hand.clientHandId) return;
    let cancelled = false;
    void createPlayHand(
      remoteSession.id,
      hand.clientHandId,
      hand.solve.flop,
      hand.index
    )
      .then((savedHand) => {
        if (cancelled) return;
        setRemoteHand(savedHand);
        setPersistenceBusy(null);
      })
      .catch((reason: unknown) => {
        if (cancelled) return;
        setPersistenceBusy(null);
        setPersistenceError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => { cancelled = true; };
  }, [persistenceMode, remoteSession, hand, remoteHand, handAttempt]);

  const inst = hand?.inst ?? null;
  const startPot = hand?.solve.pot ?? 55;
  const stack = hand?.solve.stack ?? 975;

  const preflop: PreflopDecision | null = useMemo(
    () => (inst && preflopPack ? preflopDecision(preflopPack, inst.hero, inst.hand) : null),
    [inst, preflopPack]
  );

  /**
   * `fullEvents` is the whole scripted hand; `events` is the part this
   * session plays. They differ only when the hand is still live — a hand that
   * ENDS (a fold, or an all-in with a runout to come) is shown in full,
   * because it finished on its own rather than being stopped.
   */
  const fullEvents: HandEvent[] = useMemo(
    () => (inst && preflopDone ? timeline(inst, chosen) : []),
    [inst, preflopDone, chosen]
  );
  const naturallyOver = handOver(fullEvents);
  const events: HandEvent[] = useMemo(
    () => (naturallyOver ? fullEvents : truncateAtStop(fullEvents, stopIndex)),
    [fullEvents, naturallyOver, stopIndex]
  );

  const heroCards: Card[] = useMemo(() => (inst ? holeCards(inst.hand) : []), [inst]);
  const botCards: Card[] = useMemo(() => (inst ? holeCards(inst.bot) : []), [inst]);
  const board: Card[] = useMemo(
    () => (inst && preflopDone && hand ? boardFrom(hand.solve.flop, events) : []),
    [inst, preflopDone, hand, events]
  );

  const last = events[events.length - 1];
  const atDecision = awaitingHero(events) && last?.type === "decision" ? last : null;
  const over = handOver(events) && last?.type === "end" ? last : null;

  /**
   * The hand is finished but has no result: every decision up to the stopping
   * point was made and nothing further was dealt.
   *
   * Preflop-only is the one case with no timeline to truncate — the hand is
   * done the moment the decision is answered. Everything else is detected by
   * the truncation having removed something, which is the same test the
   * server applies when deciding whether the hand may be recorded complete.
   */
  const stopped = preflopOnly
    ? preflopChosen !== null
    : !naturallyOver && events.length < fullEvents.length;
  /** Nothing left for the player to do, by either route. */
  const handFinished = Boolean(over) || stopped;

  // — playback —
  // `events` is what has HAPPENED; `revealed` is what the player has SEEN.
  // Keeping those apart is what lets the table animate at all.
  const beats = useMemo(
    () => (inst && preflopDone ? beatsFor(events, inst.hero) : []),
    [inst, preflopDone, events]
  );
  const director = useHandDirector(beats);
  const revealed = useMemo(
    () => beats.slice(0, director.applied),
    [beats, director.applied]
  );

  const potShown = useMemo(
    () =>
      revealed.reduce((sum, b) => (b.kind === "chips" ? sum + b.chips : sum), startPot),
    [revealed, startPot]
  );
  const dealtShown = revealed.filter((b) => b.kind === "board").length;
  const showdownShown = revealed.some((b) => b.kind === "showdown");

  // The flop arrives whole with the street; only turn and river are dealt as
  // events, so only those are gated on playback.
  const boardShown = useMemo(
    () => [...board.slice(0, 3), ...board.slice(3, 3 + dealtShown)],
    [board, dealtShown]
  );

  // Chips the hero has put in this hand, so the seat shows what is BEHIND
  // rather than the starting stack — a stack that never moves reads as fake.
  const wageredShown = useMemo(() => {
    const totals = { hero: 0, villain: 0 };
    for (const b of revealed) if (b.kind === "chips") totals[b.seat] += b.chips;
    return totals;
  }, [revealed]);

  // Only while the queue is still running: once it drains at a decision, a
  // chip badge left hanging over the felt reads as part of the layout.
  const lastRevealed = revealed[revealed.length - 1];
  const chipFlight =
    director.playing && lastRevealed?.kind === "chips"
      ? { seat: lastRevealed.seat, chips: lastRevealed.chips }
      : null;

  // What sits in front of each seat right now, so the felt carries the bet the
  // player is being asked to respond to.
  const bets = useMemo(() => streetBets(revealed), [revealed]);
  const potPushed = revealed.some((b) => b.kind === "pot-push");

  const heroSeat = inst?.hero === 1 ? "BTN (you)" : "BB (you)";
  const botName = inst?.hero === 1 ? "BB" : "BTN";

  // Showdown outcome, computed with the app's own evaluator.
  const outcome = useMemo(() => {
    if (!over || !inst) return null;
    const tb = over.end.tb;
    const pot = potAfter(startPot, tb);
    const heroIn = PREFLOP_CONTRIBUTION + tb[inst.hero];
    if (over.end.k === "f")
      return { text: `You fold — ${botName} takes ${bb(pot)}`, net: -heroIn, showdown: false, winner: "villain" as const };
    if (over.end.k === "bf")
      return { text: `${botName} folds — you take the pot`, net: pot - heroIn, showdown: false, winner: "hero" as const };
    const cmp = whoIsAhead(heroCards, botCards, board);
    if (cmp > 0)
      return { text: `Showdown — you win ${bb(pot)}`, net: pot - heroIn, showdown: true, winner: "hero" as const };
    if (cmp < 0)
      return { text: `Showdown — ${botName} wins ${bb(pot)}`, net: -heroIn, showdown: true, winner: "villain" as const };
    return { text: "Showdown — chopped pot", net: pot / 2 - heroIn, showdown: true, winner: "split" as const };
  }, [over, inst, startPot, heroCards, botCards, board, botName]);

  // Stacks shown on the felt. During the hand a stack only goes down; once the
  // pot is pushed the winner is actually credited, so the seat and the result
  // strip agree. Without this you can win a 35bb pot and watch your stack
  // still read what was left after you bet.
  const won = potPushed && outcome ? potShown : 0;
  const heroStackShown =
    stack - wageredShown.hero +
    (outcome?.winner === "hero" ? won : outcome?.winner === "split" ? won / 2 : 0);
  const villainStackShown =
    stack - wageredShown.villain +
    (outcome?.winner === "villain" ? won : outcome?.winner === "split" ? won / 2 : 0);

  /** The action feed, street by street, from the answered events. */
  const feed = useMemo(() => {
    if (!inst || !preflopDone) return [];
    const rows: string[] = [];
    const open = inst.hero === 1 ? "you open to 2.5bb" : "BTN opens to 2.5bb";
    const call = inst.hero === 1 ? "BB calls" : "you call";
    rows.push(`Preflop — ${open}, ${call}`);
    let street = 0;
    let line: string[] = [];
    const flush = () => {
      if (line.length) rows.push(`${STREET_NAME[street]} — ${line.join(", ")}`);
      line = [];
    };
    for (const e of events) {
      if (e.type === "card") {
        flush();
        street += 1;
      } else if (e.type === "bot") {
        line.push(botLine(e.code, botName));
      } else if (e.type === "decision" && e.chosen !== undefined) {
        line.push(heroLine(e.node.a[e.chosen]));
      }
    }
    flush();
    return rows;
  }, [inst, preflopDone, events, botName]);

  /**
   * The reviewable model of this hand — streets, decisions, and every action
   * that was available at each. Derived by `lib/play/review.ts` from the
   * instance and the hero's path, so the panel cannot drift from the hand
   * that was actually played.
   *
   * Preflop is passed as its solved node plus the hero's pick, so the review
   * derives the same verdict and EV loss the shell showed rather than being
   * handed a second, independently-computed copy of them.
   */
  const reviewModel = useMemo(() => {
    if (!inst || !hand) return null;
    return buildHandReview({
      inst,
      flop: hand.solve.flop,
      startPot,
      stack,
      chosen,
      ...(preflopDone && preflop && preflopChosen !== null
        ? { preflop: { decision: preflop, chosenKey: preflopChosen } }
        : {}),
    });
  }, [inst, hand, startPot, stack, chosen, preflopDone, preflop, preflopChosen]);

  const currentRemoteReady = Boolean(
    hand && remoteHand && remoteHand.client_hand_id === hand.clientHandId
  );
  const canAct =
    replayFrom !== null ||
    persistenceMode === "local" ||
    (persistenceMode === "remote" && currentRemoteReady && !persistenceBusy && !persistenceError);

  const replaying = replayFrom !== null;

  const recordDecision = useCallback(
    (rec: DecisionRecord) => {
      setReview((r) => [...r, rec]);
      // A replay is graded on screen but never scored: counting it would
      // inflate accuracy and EV with a hand whose runout is already known.
      if (replaying) return;
      const right = isRightVerdict(rec.verdict);
      setStats((s) => ({
        ...s,
        decisions: s.decisions + 1,
        right: s.right + (right ? 1 : 0),
        evLost: s.evLost + (rec.lossDollars ?? 0),
        blunders: s.blunders + (rec.verdict === "blunder" ? 1 : 0),
      }));
    },
    [replaying]
  );

  const reconcileDecision = useCallback(
    (local: DecisionRecord, saved: PlayDecisionReview) => {
      const savedVerdict: Verdict = saved.verdict === "ungraded" ? local.verdict : saved.verdict;
      const savedLoss = saved.ev_loss_bb === null ? null : saved.ev_loss_bb * 10;
      setReview((records) => records.map((record) =>
        record.clientDecisionId === local.clientDecisionId
          ? { ...record, verdict: savedVerdict, lossDollars: savedLoss }
          : record
      ));
      const localRight = isRightVerdict(local.verdict);
      const savedRight = isRightVerdict(savedVerdict);
      setStats((statsNow) => ({
        ...statsNow,
        right: statsNow.right + Number(savedRight) - Number(localRight),
        evLost: statsNow.evLost + (savedLoss ?? 0) - (local.lossDollars ?? 0),
        blunders:
          statsNow.blunders + Number(savedVerdict === "blunder") - Number(local.verdict === "blunder"),
      }));
    },
    []
  );

  // A live explain's answer. Runs from a promise callback, not an effect.
  // Whether the note is still worth showing is decided at render time by
  // `liveNoteView`, so a late answer for an older decision just never shows.
  const onLiveResult = useCallback(
    (t: LiveTarget, out: ExplainOutcome) => {
      if (out.kind === "ok") {
        const { text, source, ai, cached } = out;
        setLiveNote({ clientDecisionId: t.clientDecisionId, explanation: { text, source, ai, cached } });
      } else if (out.kind === "unavailable") {
        // 503/401: the toggle and any note disappear; play is untouched.
        coachLostAtRef.current = Date.now();
        updateCoachStatus("hidden");
      }
      // not_found / failed: nothing for this decision. Live has no retry.
    },
    [updateCoachStatus]
  );

  const persistDecision = useCallback(
    (local: DecisionRecord, nodePath: string, chosenActionCode: string) => {
      // Replays are never written: the server record of the original attempt
      // must survive its own "play it again" button.
      if (replaying) return;
      if (persistenceMode === "local") return;
      if (persistenceMode !== "remote" || !remoteHand) return;
      const savedHandId = remoteHand.id;
      const body = buildPlayDecisionBody(local.clientDecisionId, nodePath, chosenActionCode);
      const submit = async () => {
        setPersistenceBusy("Saving decision");
        setPersistenceError(null);
        try {
          const saved = await createPlayDecision(savedHandId, body);
          reconcileDecision(local, saved);
          retryDecisionRef.current = null;
          setPersistenceBusy(null);
          // #60 — fire-and-forget: NOT awaited, and nothing gates on it, so
          // the coach can never delay the next action. Replays never get
          // here (returned early above), so `replaying` is false.
          maybeRequestLiveNote(
            liveGate,
            {
              enabled: coachLiveOnRef.current,
              status: coachStatusRef.current,
              decisionId: saved.id,
              verdict: saved.verdict,
              replaying: false,
            },
            { clientDecisionId: local.clientDecisionId, decisionId: saved.id },
            onLiveResult
          );
        } catch (reason) {
          setPersistenceBusy(null);
          setPersistenceError(reason instanceof Error ? reason.message : String(reason));
          retryDecisionRef.current = submit;
        }
      };
      void submit();
    },
    [replaying, persistenceMode, remoteHand, reconcileDecision, liveGate, onLiveResult]
  );

  const handlePreflop = useCallback(
    (key: string) => {
      if (
        !inst || !preflop || !hand || preflopChosen !== null ||
        !canAct || decisionLockRef.current
      ) return;
      decisionLockRef.current = true;
      setPreflopChosen(key);
      const clientDecisionId = newPlayClientId();
      // M8.7A: graded from solver EVs, so preflop now carries a real EV loss
      // and counts toward the session's EV and the GTO score like any postflop
      // decision. The verdict applies the pack's measured standard error, so a
      // choice inside the sampling noise is not recorded as a mistake.
      const option = preflop.options.find((o) => o.key === key);
      const verdict: Verdict = preflopVerdict(preflop, key);
      const local: DecisionRecord = {
        clientDecisionId,
        phase: "preflop",
        street: "Preflop",
        label: option?.label ?? key,
        verdict,
        lossDollars: bbToDollars(option?.lossBb ?? 0),
      };
      recordDecision(local);
      persistDecision(local, "preflop", key);
      flashSeqRef.current += 1;
      setFlash({
        verdict,
        lossSteps: Math.round((option?.lossBb ?? 0) / 0.05),
        nonce: flashSeqRef.current,
      });
    },
    [inst, preflop, hand, preflopChosen, canAct, recordDecision, persistDecision]
  );

  const handleAction = useCallback(
    (i: number) => {
      if (!inst || !hand || !atDecision || !canAct || decisionLockRef.current) return;
      decisionLockRef.current = true;
      const node = atDecision.node;
      const clientDecisionId = newPlayClientId();
      const verdict = verdictAt(node, i);
      const local: DecisionRecord = {
        clientDecisionId,
        phase: "postflop",
        street: STREET_NAME[node.st],
        label: actionLabelBb(node.a[i], {
          potChips: potAfter(startPot, node.tb),
          toCallChips: toCallAt(node, inst.hero),
        }),
        verdict,
        lossDollars: lossDollars(node.l[i]),
      };
      recordDecision(local);
      persistDecision(local, atDecision.key || "root", node.a[i]);
      // Non-blocking: the hand advances now and the verdict rides alongside it.
      // Nothing here waits for the player to acknowledge anything.
      flashSeqRef.current += 1;
      setFlash({ verdict, lossSteps: node.l[i], nonce: flashSeqRef.current });
      setChosen((c) => [...c, i]);
    },
    [inst, hand, atDecision, canAct, startPot, recordDecision, persistDecision]
  );

  // The action commits synchronously, but React has not yet re-rendered with
  // the next decision — `decisionLockRef` closes that window against a
  // double-click or a held key. Writing a ref here is not the banned
  // setState-in-effect: nothing re-renders as a result.
  useEffect(() => {
    decisionLockRef.current = false;
  }, [chosen, preflopDone]);

  /**
   * Preflop only. It is graded against reference ranges rather than the solve,
   * so it stays a separate, explicitly-labelled step with its own hand-off
   * into the solved line — see the "reference range" note in its panel.
   * Postflop has no continue: actions commit on click.
   */
  const handleContinue = useCallback(() => {
    if (persistenceMode === "remote" && (persistenceBusy || persistenceError)) return;
    if (!preflopDone && preflopChosen !== null) {
      decisionLockRef.current = false;
      setPreflopDone(true);
    }
  }, [persistenceMode, persistenceBusy, persistenceError, preflopDone, preflopChosen]);

  const completeRemoteHand = useCallback(async () => {
    if (!remoteHand) return;
    const savedHandId = remoteHand.id;
    setPersistenceBusy("Finalizing hand");
    setPersistenceError(null);
    try {
      const completed = await updatePlayHand(savedHandId, "completed");
      setRemoteHand(completed);
      retryDecisionRef.current = null;
      setPersistenceBusy(null);
    } catch (reason) {
      setPersistenceBusy(null);
      setPersistenceError(reason instanceof Error ? reason.message : String(reason));
      retryDecisionRef.current = async () => {
        completionAttemptedRef.current = null;
        setPersistenceError(null);
      };
    }
  }, [remoteHand]);

  // Completion is a separate server validation: a collection of decisions is
  // not called complete until its stored path reaches this instance's terminal
  // OR the session's stopping point, which the server decides for itself from
  // the frozen config. A stopped hand is COMPLETE, never abandoned — an
  // abandoned hand is excluded from every M11 coaching aggregate, and a
  // preflop-only rep is a full unit of practice.
  useEffect(() => {
    if (
      !handFinished || replaying || persistenceMode !== "remote" || !remoteHand ||
      remoteHand.status !== "incomplete" || persistenceBusy || persistenceError ||
      completionAttemptedRef.current === remoteHand.id
    ) return;
    completionAttemptedRef.current = remoteHand.id;
    void completeRemoteHand();
  }, [handFinished, replaying, persistenceMode, remoteHand, persistenceBusy, persistenceError, completeRemoteHand]);

  /** The seat the player chose at setup, in the pack's 0=BB / 1=BTN terms. */
  const heroSeatWanted: 0 | 1 = config.heroPosition === "BTN" ? 1 : 0;

  const handleStartTraining = useCallback(() => {
    if (!manifest || started) return;
    setStarted(true);
    dealNext(manifest, config.heroPosition === "BTN" ? 1 : 0);
  }, [manifest, started, dealNext, config.heroPosition]);

  const canDealNext =
    persistenceMode === "local" ||
    (persistenceMode === "remote" && remoteHand?.status === "completed");

  const handleNextHand = useCallback(() => {
    if (!manifest || dealingRef.current || !canDealNext) return;
    // Counts DEALT hands, and this fires exactly once per dealt hand however
    // many replays happened in between — so it must not be gated on
    // `replaying`. It was, briefly, on the reasoning that a replay is not a
    // hand: true, but the hand being left is the original, which had not been
    // counted yet, so replaying before moving on silently lost it from the
    // session total. The replay is kept out of the count by never reaching
    // here, not by a guard.
    setStats((s) => ({ ...s, hands: s.hands + 1 }));
    // #60 — a new hand makes any waiting live request stale; skip the call.
    liveGate.cancelPending();
    // If the coach went away mid-session (a transient 503), look again now
    // and then — the client reopens its latch when status says yes.
    if (remote && shouldRecheckCoach(coachLostAtRef.current, Date.now())) {
      coachLostAtRef.current = Date.now();
      void coachLiveClient.status().then((ok) => {
        if (!ok) return;
        coachLostAtRef.current = null;
        updateCoachStatus("available");
      });
    }
    dealNext(manifest, heroSeatWanted);
  }, [
    manifest, canDealNext, dealNext, heroSeatWanted,
    liveGate, remote, coachLiveClient, updateCoachStatus,
  ]);

  const handleToggleCoachLive = useCallback(() => {
    const next = !coachLiveOnRef.current;
    coachLiveOnRef.current = next;
    setCoachLiveOn(next);
    writeCoachLive(next);
    // Off drops anything waiting; the visible note hides via liveNoteView.
    if (!next) liveGate.cancelPending();
  }, [liveGate]);

  /**
   * Start a replay of the current hand from `prefix` — the hero actions to
   * re-apply before handing control back.
   *
   * `[]` with `restartPreflop` is Repeat Hand; a longer prefix is Play From
   * Here. Both keep the identical instance, so the cards, the bot's scripted
   * responses, the runout and the solve version are all unchanged by
   * construction: nothing is re-sampled, because the instance IS the script.
   */
  const startReplay = useCallback(
    (prefix: number[], from: { index: number; street: string }, restartPreflop: boolean) => {
      if (!inst) return;
      // Captured once: a replay of a replay must still return to the real
      // attempt, not to the previous replay.
      if (!originalRef.current) {
        originalRef.current = { chosen, preflopChosen, review };
      }
      setReplayFrom(from);
      setChosen(prefix);
      setFlash(null);
      decisionLockRef.current = false;
      if (restartPreflop) {
        setPreflopChosen(null);
        setPreflopDone(false);
        setReview([]);
      } else {
        setReview((r) => r.slice(0, prefix.length + (preflopChosen !== null ? 1 : 0)));
      }
    },
    [inst, chosen, preflopChosen, review]
  );

  const handleRepeatHand = useCallback(() => {
    startReplay([], { index: 0, street: "preflop" }, true);
  }, [startReplay]);

  const handlePlayFrom = useCallback(
    (decision: ReviewDecision) => {
      if (decision.replayPrefix === null) return;
      startReplay(decision.replayPrefix, { index: decision.index, street: decision.street }, false);
    },
    [startReplay]
  );

  /** Restore the real attempt exactly as it was played. */
  const exitReplay = useCallback(() => {
    const saved = originalRef.current;
    if (!saved) return;
    setChosen(saved.chosen);
    setPreflopChosen(saved.preflopChosen);
    setPreflopDone(true);
    setReview(saved.review);
    setReplayFrom(null);
    originalRef.current = null;
    setFlash(null);
    decisionLockRef.current = false;
  }, []);

  const retryPersistence = useCallback(() => {
    if (retryDecisionRef.current) {
      void retryDecisionRef.current();
    } else if (persistenceMode === "unavailable") {
      setPersistenceMode("connecting");
      setPersistenceBusy("Connecting history");
      setPersistenceError(null);
      setSessionAttempt((attempt) => attempt + 1);
    } else if (persistenceMode === "remote") {
      setPersistenceBusy("Saving dealt hand");
      setPersistenceError(null);
      setHandAttempt((attempt) => attempt + 1);
    }
  }, [persistenceMode]);

  // Keyboard: 1..n pick an action, F/C fold or check-call, Enter/N deal the
  // next hand, any other key skips the remaining playback.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      // On the setup screen Enter starts training. The button advertises the
      // shortcut, so it has to exist — a keyhint for a key that does nothing
      // is worse than no keyhint.
      if (!started) {
        if (e.key === "Enter") {
          e.preventDefault();
          handleStartTraining();
        }
        return;
      }

      if (e.key === "Enter" || e.key.toUpperCase() === "N") {
        e.preventDefault();
        if (handFinished) handleNextHand();
        else handleContinue();
        return;
      }
      // R repeats the completed hand. Only once it is over: mid-hand it would
      // be a way to take a decision back after seeing the verdict.
      if (handFinished && e.key.toUpperCase() === "R") {
        e.preventDefault();
        handleRepeatHand();
        return;
      }

      // Any key skips playback. Checked before the action keys so a player
      // hammering "2" to bet does not have the skip swallow their action.
      if (director.playing) {
        e.preventDefault();
        director.skip();
        return;
      }

      // F folds and C checks-or-calls. There is deliberately no R: a node can
      // offer several raise sizes, so one key cannot name a raise
      // unambiguously, and "the first raise" would submit a size nobody chose.
      if (atDecision) {
        const key = e.key.toUpperCase();
        if (key === "F" || key === "C") {
          const wanted = key === "F" ? ["fold"] : ["check", "call"];
          const idx = atDecision.node.a.findIndex((code) =>
            wanted.includes(parseAction(code).kind)
          );
          if (idx >= 0) {
            e.preventDefault();
            handleAction(idx);
            return;
          }
        }
      }

      const idx = Number(e.key) - 1;
      if (!Number.isInteger(idx) || idx < 0) return;
      if (!preflopDone && preflop && preflopChosen === null) {
        if (idx < preflop.options.length) {
          e.preventDefault();
          handlePreflop(preflop.options[idx].key);
        }
      } else if (atDecision && idx < atDecision.node.a.length) {
        e.preventDefault();
        handleAction(idx);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    over, handFinished, preflopDone, preflop, preflopChosen, atDecision, director,
    handleNextHand, handleContinue, handlePreflop, handleAction, handleRepeatHand,
    started, handleStartTraining,
  ]);

  if (loadError) {
    return (
      <main className="page">
        <div className="blueprint" style={{ padding: "var(--space-6)" }}>
          <p>Could not load the play-mode data: {loadError}</p>
          <p style={{ fontSize: 13 }}>
            The solve files live under{" "}
            <code>/solves/{SPOT}/{PLAY_SOLVE_PACK_FINGERPRINT}/</code> — run
            <code> solver/run-all.sh</code> and <code>solver/publish.sh</code> to build them.
          </p>
        </div>
      </main>
    );
  }

  // M10A: the setup screen IS the entry state. Nothing is dealt until the
  // player has said what they want to practise.
  if (!started) {
    return (
      <main className="page">
        <PracticeSetup
          config={config}
          onChange={setConfig}
          onStart={handleStartTraining}
          loading={!manifest}
        />
      </main>
    );
  }

  if (!inst || !hand || !preflop) {
    return (
      <main className="page">
        <div className="blueprint" style={{ padding: "var(--space-6)" }}>Dealing…</div>
      </main>
    );
  }

  const decisionsThisHand = review.length;
  const accuracy =
    stats.decisions > 0 ? Math.round((stats.right / stats.decisions) * 100) : null;

  // Money strip for the current state.
  const stripNode = atDecision?.node ?? null;
  // A stopped hand has no pending decision to read the pot from, so it comes
  // from the node the hand stopped at instead.
  const stripBets = stripNode?.tb ?? (() => {
    for (let i = events.length - 1; i >= 0; i--) {
      const event = events[i];
      if (event.type === "decision") return event.node.tb;
    }
    return null;
  })();
  const strip = (() => {
    if (over) {
      return [
        { label: "Final pot", value: bb(potAfter(startPot, over.end.tb)) },
        { label: "Your result", value: signedBb(outcome?.net ?? 0) },
      ];
    }
    if (stopped && !preflopOnly && stripBets) {
      // A stopped hand has a real pot and no result — it was not played out,
      // so there is nothing to report as won or lost.
      return [
        { label: "Pot", value: bb(potAfter(startPot, stripBets)) },
        { label: "Result", value: "Not played out" },
      ];
    }
    if (!preflopDone) {
      return [
        { label: "Blinds", value: "0.5 / 1bb" },
        { label: "Effective stacks", value: bb(1000) },
      ];
    }
    if (stripNode) {
      const pot = potAfter(startPot, stripNode.tb);
      const toCall = toCallAt(stripNode, inst.hero);
      return [
        { label: "Pot", value: bb(pot) },
        ...(toCall > 0 ? [{ label: "To call", value: bb(toCall) }] : []),
        { label: "Behind", value: bb(stack - stripNode.tb[inst.hero]) },
      ];
    }
    return [{ label: "Pot", value: bb(startPot) }];
  })();

  return (
    <main className="page">
      <div className="switcher">
        <div className="left">
          <div style={{ display: "flex", flexDirection: "column" }}>
            <span
              style={{
                fontFamily: "var(--font-heading)", fontWeight: 600, fontSize: 24,
                lineHeight: 1.05, letterSpacing: ".02em", textTransform: "uppercase",
              }}
            >
              BTN vs BB — single-raised pot
            </span>
          </div>
        </div>
        <div className="right">
          <span className="tag tag-neutral">100bb · simplified tree</span>
          <span className="tag tag-outline">{heroSeat}</span>
          {/* #60 — a button, NOT a checkbox: the keyboard handler ignores
              INPUT targets, so a focused checkbox would swallow 1–4/F/C/N. */}
          {toggleVisible(effectiveCoachStatus) && (
            <button
              type="button"
              className="btn btn-secondary btn-caps"
              aria-pressed={coachLiveOn}
              title="Short AI-written notes after each graded decision"
              style={{ minHeight: 44 }}
              onClick={handleToggleCoachLive}
            >
              Coach notes: {coachLiveOn ? "On" : "Off"}
            </button>
          )}
          {/* Back to setup between hands, never mid-hand: leaving a dealt
              hand would strand its incomplete server record. */}
          <button
            type="button"
            className="btn btn-secondary btn-caps"
            disabled={!handFinished && review.length > 0}
            title={
              !handFinished && review.length > 0
                ? "Finish the hand first — leaving now would strand its saved record."
                : undefined
            }
            onClick={() => setStarted(false)}
          >
            Change setup
          </button>
        </div>
      </div>

      <div className="drill-layout">
        <div>
          <div className="blueprint" style={{ padding: "var(--space-6)" }}>
            <div
              style={{
                display: "flex", alignItems: "center", gap: "var(--space-3)",
                flexWrap: "wrap", marginBottom: "var(--space-3)",
              }}
            >
              <span className="label accent">
                {handFinished
                  ? "Hand complete"
                  : !preflopDone
                    ? "Preflop"
                    : STREET_NAME[stripNode?.st ?? 0]}
              </span>
              <span className="tag tag-neutral">Hand {stats.hands + 1}</span>
              <span className="label" style={{ marginLeft: "auto" }}>
                {SPOT}
              </span>
            </div>

            {replayFrom && (
              <div className="pt-replay-banner">
                <span className="pt-replay-mark" aria-hidden="true">↺</span>
                <div>
                  <strong>
                    Replaying from the {replayFrom.street}
                  </strong>
                  <span>
                    Same cards, same runout, same solve. Graded live, but not recorded — your
                    original hand is saved and unchanged.
                  </span>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-caps"
                  onClick={exitReplay}
                >
                  Back to the original
                </button>
              </div>
            )}

            {/* Click anywhere on the table to skip the rest of the playback. */}
            <div className="pt-stage" onClick={director.skip}>
              <PokerTable
                heroPosition={inst.hero === 1 ? "BTN" : "BB"}
                villainPosition={inst.hero === 1 ? "BB" : "BTN"}
                heroCards={heroCards}
                villainCards={botCards}
                showdown={showdownShown}
                board={boardShown}
                potChips={potShown}
                heroStackChips={heroStackShown}
                villainStackChips={villainStackShown}
                activeSeat={director.playing ? "villain" : atDecision ? "hero" : null}
                bets={bets}
                chipFlight={chipFlight}
                spotLabel={SPOT}
              />
              <VerdictFlash
                verdict={flash?.verdict ?? null}
                lossSteps={flash?.lossSteps ?? null}
                nonce={flash?.nonce ?? 0}
              />
            </div>
            {director.playing && (
              <div className="pt-skip label">press any key to skip</div>
            )}

            <MoneyStrip items={strip} />

            {feed.length > 0 && (
              <div style={{ margin: "0 0 var(--space-4)", display: "flex", flexDirection: "column", gap: 3 }}>
                {feed.map((row) => (
                  <div key={row} className="text-dim" style={{ fontSize: 12.5 }}>
                    {row}
                  </div>
                ))}
              </div>
            )}

            {/* — preflop decision — */}
            {!preflopDone && (
              <>
                <h2 style={{ fontSize: 26, lineHeight: 1.1, margin: "0 0 var(--space-2)" }}>
                  {inst.hero === 1
                    ? `Folded to you on the button with ${preflop.notation}.`
                    : `BTN opens to 2.5bb. You're in the big blind with ${preflop.notation}.`}
                </h2>
                <div className={`opts ${preflop.options.length === 2 ? "two" : "grid3"}`}>
                  {preflop.options.map((o, i) => {
                    let state: OptionButtonState = canAct ? "idle" : "disabled";
                    if (preflopChosen !== null) {
                      // An action inside the measured noise is shown as fine,
                      // because at this sample size it genuinely is: the pack
                      // cannot separate it from best. Marking it wrong would
                      // be a verdict the data does not support.
                      if (o.key === preflop.answer || o.indistinguishable) state = "correct";
                      else if (o.key === preflopChosen) state = "wrong";
                      else state = "disabled";
                    }
                    return (
                      <OptionButton key={o.key} keyHint={String(i + 1)} state={state} onClick={() => handlePreflop(o.key)}>
                        {o.label}
                      </OptionButton>
                    );
                  })}
                </div>
                {preflopChosen !== null && (
                  <div className={`fb${isRightVerdict(review[0]?.verdict ?? "blunder") ? "" : " no"}`}>
                    <div className="bar">
                      <span className="word">{VERDICT_WORD[review[0]?.verdict ?? "blunder"]}</span>
                      <span className="xp">
                        {(() => {
                          const chosenOption = preflop.options.find((o) => o.key === preflopChosen);
                          const loss = chosenOption?.lossBb ?? 0;
                          if (preflop.tooCloseToCall) {
                            return `Too close to call at this solve\u2019s precision (±${bbLossExact(preflop.seBb)})`;
                          }
                          if (loss === 0) return "Highest EV";
                          if (chosenOption?.indistinguishable) {
                            return `Costs ${bbLossExact(loss)}, inside this hand's ±${bbLossExact(preflop.seBb)} margin`;
                          }
                          return `Costs ${bbLossExact(loss)} against the solver\u2019s best`;
                        })()}
                        {!preflopOnly && preflopChosen !== preflop.continues &&
                          ` — the hand continues down the solved line (${inst.hero === 1 ? "you open, BB calls" : "you call"})`}
                      </span>
                    </div>
                    <div className="body">
                      <div className="actions">
                        {/* Preflop-only deals no flop, so there is nothing to
                            continue TO — the decision was the hand. Offering
                            "See the flop" here and then not dealing one is the
                            failure the setup model exists to prevent. */}
                        <button
                          className="btn btn-primary blueprint btn-caps"
                          disabled={
                            preflopOnly
                              ? !canDealNext
                              : persistenceMode === "remote" &&
                                Boolean(persistenceBusy || persistenceError)
                          }
                          onClick={preflopOnly ? handleNextHand : handleContinue}
                        >
                          {persistenceBusy === "Saving decision"
                            ? "Saving…"
                            : persistenceBusy === "Finalizing hand"
                              ? "Finalizing…"
                              : preflopOnly
                                ? "Next hand"
                                : "See the flop"}
                          <span className="keyhint">N</span>
                        </button>
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}

            {/* — postflop decision — */}
            {preflopDone && atDecision && (
              <>
                <h2 style={{ fontSize: 26, lineHeight: 1.1, margin: "0 0 var(--space-2)" }}>
                  {director.playing
                    ? "…"
                    : toCallAt(atDecision.node, inst.hero) > 0
                      ? `${botName} bets — your move.`
                      : "Your move."}
                </h2>
                <ActionBar
                  codes={atDecision.node.a}
                  potChips={potAfter(startPot, atDecision.node.tb)}
                  toCallChips={toCallAt(atDecision.node, inst.hero)}
                  disabled={!canAct || director.playing}
                  onAct={handleAction}
                />
              </>
            )}

            {/* #60 — the live note: one slot below every control, so it only
                grows the page downwards. Always mounted (its live region must
                exist before text arrives); empty draws nothing visible. */}
            <CoachNote
              explanation={liveNoteView({
                enabled: coachLiveOn,
                status: effectiveCoachStatus,
                replaying,
                latestClientDecisionId: review[review.length - 1]?.clientDecisionId,
                note: liveNote,
              })}
            />

            {/* — hand over — */}
            {over && outcome && (() => {
              // The banner's colour answers "did you play it well?", never
              // "did the chips come your way?". `.fb` is the app-wide answer
              // feedback panel — every drill and lesson teaches that its red
              // means "you were wrong" — so colouring it by the pot made a
              // CORRECT fold open in red while the review below called the
              // same fold the best move. The worst graded verdict decides the
              // tone; the chip result is still shown, but as neutral fact,
              // because losing the pot is not a statement about the play.
              const blunders = review.filter((r) => r.verdict === "blunder").length;
              const inaccuracies = review.filter((r) => r.verdict === "inaccuracy").length;
              const tone = blunders > 0 ? " no" : inaccuracies > 0 ? " warn" : "";
              const word =
                blunders > 1 ? `${blunders} blunders`
                : blunders === 1 ? "Blunder"
                : inaccuracies > 1 ? `${inaccuracies} inaccuracies`
                : inaccuracies === 1 ? "Inaccuracy"
                : "No mistakes";
              const evLost = review.reduce((sum, r) => sum + (r.lossDollars ?? 0), 0);
              return (
              <>
                <div className={`fb${tone}`}>
                  <div className="bar">
                    <span className="word">{word}</span>
                    <span className="xp">
                      {evLost > 0 ? `−${bb(evLost)} EV` : "0bb EV lost"}
                    </span>
                    <span className="run">
                      {outcome.text} · {signedBb(outcome.net)}
                    </span>
                  </div>
                  <div className="body">
                    <WorkTable>
                      {review.map((r) => (
                        <WorkRow
                          key={r.clientDecisionId}
                          label={`${r.street} — ${r.label}`}
                          value={`${VERDICT_WORD[r.verdict]}${
                            r.lossDollars === null
                              ? " · EV unknown"
                              : r.lossDollars > 0 ? ` · −${bb(r.lossDollars)}` : ""
                          }`}
                        />
                      ))}
                    </WorkTable>
                  </div>
                </div>

                {/* M10C/M10D: score, street tabs, decision navigation, node
                    detail, and the two replay continuations. */}
                {reviewModel && (
                  <HandSummary
                    model={reviewModel}
                    onRepeatHand={handleRepeatHand}
                    onPlayFrom={handlePlayFrom}
                    busy={Boolean(persistenceBusy)}
                  />
                )}
              </>
              );
            })()}

            {/* — stopped at the configured street, not played out — */}
            {stopped && !preflopOnly && (
              <>
                <div className="note">
                  <div className="note-title">
                    Stopped after the {STOPPING_POINT_LABEL[config.stoppingPoint].toLowerCase()}
                  </div>
                  {/* No result, and deliberately so. The hand was not played
                      out, so there is no pot won or lost — the EV of the
                      decisions IS the outcome. Showing a chip result here
                      would be inventing one. */}
                  Every decision through this street was graded. The rest of the hand was
                  not dealt, so there is no showdown — your EV on the decisions is the
                  whole of the result.
                </div>
                {reviewModel && (
                  <HandSummary
                    model={reviewModel}
                    onRepeatHand={handleRepeatHand}
                    onPlayFrom={handlePlayFrom}
                    busy={Boolean(persistenceBusy)}
                  />
                )}
              </>
            )}

            {/* The hand-complete controls live in the same slot as the action
                bar, as a direct child of the tall page container. Sticking them
                inside the review panel does not work — the panel ends a few
                pixels below them, so there is no range to stick within, and the
                primary action ends up below the fold behind a long review. */}
            {((over && outcome) || (stopped && !preflopOnly)) && (
              <div className="pt-endbar">
                <button
                  className="btn btn-primary blueprint btn-caps"
                  disabled={!canDealNext}
                  onClick={handleNextHand}
                >
                  {persistenceBusy === "Finalizing hand" ? "Finalizing…" : "Next hand"}
                  <span className="keyhint">N</span>
                </button>
                {remoteHand?.status === "completed" && (
                  <Link
                    className="btn btn-secondary btn-caps"
                    href={`/play/history/${encodeURIComponent(remoteHand.id)}`}
                  >
                    Open saved review
                  </Link>
                )}
                <span className="hint">or Enter</span>
              </div>
            )}
          </div>
        </div>

        <aside className="drill-rail">
          <div className="session-box">
            <div className="head">
              <span>This session</span>
              <span>page stats</span>
            </div>
            <div className="cells">
              <div className="cell" style={{ borderRight: "1px solid var(--color-divider)", borderBottom: "1px solid var(--color-divider)" }}>
                <div className="k">Hands</div>
                <div className="v">{stats.hands + (decisionsThisHand > 0 ? 1 : 0)}</div>
              </div>
              <div className="cell" style={{ borderBottom: "1px solid var(--color-divider)" }}>
                <div className="k">Decisions</div>
                <div className="v">{stats.decisions}</div>
              </div>
              <div className="cell" style={{ borderRight: "1px solid var(--color-divider)" }}>
                <div className="k">Accuracy</div>
                <div className="v">{accuracy !== null ? `${accuracy}%` : "—"}</div>
              </div>
              <div className="cell">
                <div className="k">EV lost</div>
                <div className="v">{stats.evLost > 0 ? `−${bb(stats.evLost)}` : "0bb"}</div>
              </div>
            </div>
            <div className="foot">
              <span>Blunders</span>
              <span>{stats.blunders}</span>
            </div>
          </div>

          <div className="blueprint" style={{ padding: "var(--space-4)" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "var(--space-2)", marginBottom: "var(--space-2)" }}>
              <div className="label">Hand history</div>
              <span
                className={`tag ${persistenceMode === "remote" ? "tag-neutral" : "tag-outline"}`}
                style={{ marginLeft: "auto" }}
              >
                {remoteHand?.status === "completed"
                  ? "saved"
                  : persistenceMode === "remote" ? (persistenceBusy ? "saving" : "connected")
                    : persistenceMode === "local" ? "local only" : "unavailable"}
              </span>
            </div>
            <p
              style={{
                fontSize: 12.5, margin: "0 0 var(--space-3)",
                color: "color-mix(in srgb, var(--color-text) 70%, transparent)",
              }}
            >
              {persistenceMode === "remote"
                ? (persistenceBusy ?? "Every choice is graded and stored by the authenticated API.")
                : persistenceMode === "local"
                  ? "This hand works locally, but it will not be available after a reload."
                  : "Play is paused until durable history reconnects."}
            </p>
            {persistenceError && persistenceMode !== "local" && (
              <div className="note critl" style={{ margin: "0 0 var(--space-3)", fontSize: 12.5 }}>
                {persistenceError}
              </div>
            )}
            <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
              <Link className="btn btn-secondary btn-caps" href="/play/history">Recent hands</Link>
              {persistenceError && persistenceMode !== "local" && (
                <button className="btn btn-secondary btn-caps" onClick={retryPersistence}>Retry save</button>
              )}
            </div>
          </div>

          <div className="blueprint" style={{ padding: "var(--space-4)" }}>
            <div className="label" style={{ marginBottom: "var(--space-2)" }}>
              This spot
            </div>
            <p style={{ fontSize: 12.5, margin: 0, color: "color-mix(in srgb, var(--color-text) 70%, transparent)" }}>
              BTN opens 2.5bb, BB calls — solved to &lt;0.3% pot exploitability on a
              simplified tree (one bet size per street, one raise size). Both preflop
              and postflop are graded against solver EVs; amounts and EV losses are
              shown in big blinds. The preflop solve prices a tree in which BB never
              3-bets and the small blind is dead, so its opening range is far wider
              than a real 6-max button range — read it as this game&rsquo;s equilibrium,
              not as advice for a live table.
            </p>
          </div>

          <div className="blueprint" style={{ padding: "var(--space-4)" }}>
            <div className="label" style={{ marginBottom: "var(--space-3)" }}>
              Keyboard
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 13 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="keycap">1</span>
                <span className="keycap">4</span>
                pick an action
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="keycap">F</span>
                <span className="keycap">C</span>
                fold / check-call
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="keycap">N</span>
                <span className="keycap">Enter</span>
                next hand
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="keycap">R</span>
                repeat the hand
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="keycap">any</span>
                skip the animation
              </div>
            </div>
          </div>
        </aside>
      </div>
    </main>
  );
}
