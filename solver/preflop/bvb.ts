/**
 * The SB-vs-BB blind battle: the range-update driver for M10E (#9).
 *
 *   postflop root EVs (two subgames) + all-in equity
 *     -> two-player CFR on the blind-battle subtree
 *     -> the ranges that reach each subgame
 *     -> damped (fictitious play over realization plans), floored
 *     -> re-solve postflop with those ranges, repeat
 *
 * WHY ONLY THE BLIND BATTLE. The M8.7F batch (`solver/ev-strat/`) solved four
 * postflop subgames. Only two of them close a whole preflop subtree: once
 * UTG..BTN fold, SB can fold, or open to 2.5bb; BB can fold, call (the
 * `l1-sb-bb-p50-s975` single-raised pot) or 3-bet to 7.5bb; SB can then fold,
 * call (the `l2-sb-bb-p150-s925` 3-bet pot) or jam; a called jam is all-in
 * equity. Every terminal is priced. The p60/p65 subgames have no solved 3-bet
 * pot behind them, so a tree using them would have to invent one.
 *
 * WHY CFR HERE AND NOT THE BEST-RESPONSE THRESHOLD OF `rangeUpdate.ts`. The
 * BTN-vs-BB slice had no 3-bet, so with fixed EVs BB's call was a threshold.
 * Here BB's 3-bet frequency and SB's call/jam frequency are best responses to
 * EACH OTHER inside one pass, so the inner fixed point has to be found. The
 * subtree is two-player, so CFR converges and NashConv measures how close.
 *
 * WHY THE OUTER LOOP AT ALL. A root-EV table prices hand X against the range
 * the subgame was solved WITH. Pass 1 (`ev-strat`) was solved 100% vs 100%,
 * which is nobody's range; docs/14 §"BLOCKER" explains why that is a start,
 * not an answer. Each pass re-solves the two subgames with the ranges the
 * previous pass's preflop strategy actually sends there.
 *
 * DAMPING IS ON REALIZATION PLANS. A realization plan is, per class, the
 * probability a player plays to each of their sequences (open; open-then-call;
 * flat; 3-bet; ...). Averaging plans is fictitious play in sequence form: the
 * average of two plans is itself a plan, and the subgame ranges ARE plan
 * entries. Averaging behaviour (per-node) strategies instead would not be.
 *
 * THE FLOOR IS APPLIED ONLY TO THE RANGE FILES. The postflop solver needs
 * every hand present at some weight so every hand keeps an EV (docs/14,
 * iteration 2's coverage leak). The plan itself is kept unfloored, so damping
 * averages what was actually played, not what was padded for the solver.
 *
 * UNITS: chips, 10 = 1bb. Root EVs are each player's SHARE OF THE POT.
 */
import { readFileSync } from "node:fs";

import {
  CLASSES,
  N_CLASSES,
  PRIOR,
  findNode,
  nashConv,
  solve,
  type CfrResult,
  type NashConvResult,
  type TerminalValuer,
} from "./cfr";
import { COMBO_COUNT, type EvTable } from "./evtable";
import { FLOOR, formatRangeString, gridHands, type RangeFile } from "./rangeUpdate";
import { buildTree, POS, type Tree } from "./tree";

/** Everyone before the small blind folds. */
export const BVB_HISTORY = "UTG:f,HJ:f,CO:f,BTN:f";

export interface SubgameSpec {
  spot: string;
  pot: number;
  stack: number;
}

/** The two postflop games the blind battle reaches, exactly as tree.ts names them. */
export const SUBGAMES = {
  srp: { spot: "l1-sb-bb-p50-s975", pot: 50, stack: 975 },
  threebet: { spot: "l2-sb-bb-p150-s925", pot: 150, stack: 925 },
} as const satisfies Record<string, SubgameSpec>;

/**
 * The stopping rule, fixed before any pass was run.
 *
 * 1. `stabilityRatio`: the median |change| of the class EVs between two
 *    consecutive passes, as a fraction of the median class SE (accuracy.ts's
 *    `stability`). Below 0.1 on BOTH subgames. This is the project's standing
 *    rule (docs/14 "CORRECTION 2026-08-07"): another pass would chase a change
 *    ten times smaller than the noise on the same numbers.
 * 2. `nashConvBb`: the ranges that were SOLVED in a pass, evaluated against
 *    the EVs that very solve produced, leave less than 0.05bb per blind battle
 *    to a best response (NashConv, summed over both players). Half the 0.10bb
 *    "correct" band. This catches what (1) cannot: EV movement shrinks by
 *    construction under damping, NashConv does not.
 */
export const CONVERGENCE = { stabilityRatio: 0.1, nashConvBb: 0.05 } as const;

export function isConverged(m: {
  stability: { srp: number; threebet: number } | null;
  nashConvBb: number;
}): boolean {
  if (!m.stability) return false;
  return (
    m.stability.srp < CONVERGENCE.stabilityRatio &&
    m.stability.threebet < CONVERGENCE.stabilityRatio &&
    m.nashConvBb < CONVERGENCE.nashConvBb
  );
}

/** Per-class root EVs (share of the pot, chips), in `CLASSES` order. */
export interface ClassEv {
  oop: Float64Array;
  ip: Float64Array;
}

export interface BvbEvs {
  srp: ClassEv;
  threebet: ClassEv;
}

/**
 * Class means of one subgame's EV table, refusing anything that cannot price
 * every hand or that was solved for a different pot.
 */
export function classEv(table: EvTable, spec: SubgameSpec): ClassEv {
  if (table.pot !== spec.pot || table.stack !== spec.stack) {
    throw new Error(
      `${spec.spot}: EV table has pot ${table.pot} / stack ${table.stack}, ` +
        `expected ${spec.pot} / ${spec.stack}`,
    );
  }
  for (const p of [0, 1] as const) {
    const n = table.coverage(p);
    if (n !== COMBO_COUNT) {
      throw new Error(`${spec.spot}: coverage ${n}/${COMBO_COUNT} for player ${p}`);
    }
  }
  const mk = (p: 0 | 1) => {
    const m = table.classMean(p);
    return Float64Array.from(CLASSES, (c) => {
      const v = m.get(c);
      if (v === undefined) throw new Error(`${spec.spot}: no EV for ${c}`);
      return v;
    });
  };
  return { oop: mk(0), ip: mk(1) };
}

/** `equity-169.json` as a flat [hero * 169 + villain] matrix in `CLASSES` order. */
export function loadEquity(
  path = new URL("./equity-169.json", import.meta.url).pathname,
): Float64Array {
  const d = JSON.parse(readFileSync(path, "utf8")) as {
    classes: string[];
    table: Record<string, Record<string, number>>;
  };
  const out = new Float64Array(N_CLASSES * N_CLASSES);
  CLASSES.forEach((h, i) => {
    CLASSES.forEach((v, j) => {
      const e = d.table[h]?.[v];
      if (e === undefined) throw new Error(`equity table has no ${h} vs ${v}`);
      out[i * N_CLASSES + j] = e;
    });
  });
  return out;
}

/**
 * Net chips for a player holding class `c` at a blind-battle terminal.
 *
 * Postflop terminals use the root-EV table of their subgame: SB is out of
 * position (player 0), BB in position (player 1). A called jam is equity
 * against the opponent's range at that node — the only terminal whose value
 * depends on the opponent's range within a pass, which is why cfr.ts passes
 * it in.
 */
export function bvbValuer(evs: BvbEvs, equity: Float64Array): TerminalValuer {
  return (t, player, c, oppRange) => {
    const pot = POS.reduce((s, p) => s + t.contrib[p], 0);
    const put = t.contrib[player];
    if (!t.live.includes(player)) return -put;
    if (t.live.length === 1) return pot - put;
    if (t.kind === "allin") {
      if (!oppRange) throw new Error("all-in terminal without an opponent range");
      let eq = 0;
      for (let k = 0; k < N_CLASSES; k++) eq += oppRange[k] * equity[c * N_CLASSES + k];
      return eq * pot - put;
    }
    const spec =
      t.subgame === SUBGAMES.srp.spot
        ? evs.srp
        : t.subgame === SUBGAMES.threebet.spot
          ? evs.threebet
          : undefined;
    if (!spec) throw new Error(`no EVs for subgame ${t.subgame}`);
    if (t.oop !== "SB" || t.ip !== "BB") throw new Error(`unexpected seats in ${t.subgame}`);
    return (player === "SB" ? spec.oop[c] : spec.ip[c]) - put;
  };
}

export function bvbTree(): Tree {
  return buildTree();
}

export interface BvbNodes {
  sbOpen: number;
  bbVsOpen: number;
  sbVs3bet: number;
  bbVs4bet: number;
}

export function bvbNodes(tree: Tree): BvbNodes {
  return {
    sbOpen: findNode(tree, BVB_HISTORY),
    bbVsOpen: findNode(tree, `${BVB_HISTORY},SB:r`),
    sbVs3bet: findNode(tree, `${BVB_HISTORY},SB:r,BB:r`),
    bbVs4bet: findNode(tree, `${BVB_HISTORY},SB:r,BB:r,SB:r`),
  };
}

/**
 * Realization plan, per class: the probability of playing to each sequence.
 * Action orders are tree.ts's: SB open [f,r]; BB vs open [f,c,r];
 * SB vs 3-bet [f,c,r]; BB vs jam [f,c].
 */
export interface Plan {
  /** SB opens. */
  sbOpen: Float64Array;
  /** SB opens, then calls the 3-bet. */
  sbCall3: Float64Array;
  /** SB opens, then jams over the 3-bet. */
  sbJam: Float64Array;
  /** BB flats the open. */
  bbCall: Float64Array;
  /** BB 3-bets the open. */
  bb3bet: Float64Array;
  /** BB 3-bets, then calls the jam. */
  bbCallJam: Float64Array;
}

export const PLAN_KEYS = ["sbOpen", "sbCall3", "sbJam", "bbCall", "bb3bet", "bbCallJam"] as const;

export function planFromStrategy(tree: Tree, s: ReadonlyMap<number, Float64Array>): Plan {
  const n = bvbNodes(tree);
  const get = (id: number) => {
    const a = s.get(id);
    if (!a) throw new Error(`strategy has no node ${id}`);
    return a;
  };
  const so = get(n.sbOpen);
  const bo = get(n.bbVsOpen);
  const s3 = get(n.sbVs3bet);
  const b4 = get(n.bbVs4bet);
  const plan = emptyPlan();
  for (let c = 0; c < N_CLASSES; c++) {
    plan.sbOpen[c] = so[c * 2 + 1];
    plan.sbCall3[c] = plan.sbOpen[c] * s3[c * 3 + 1];
    plan.sbJam[c] = plan.sbOpen[c] * s3[c * 3 + 2];
    plan.bbCall[c] = bo[c * 3 + 1];
    plan.bb3bet[c] = bo[c * 3 + 2];
    plan.bbCallJam[c] = plan.bb3bet[c] * b4[c * 2 + 1];
  }
  return plan;
}

function emptyPlan(): Plan {
  return Object.fromEntries(PLAN_KEYS.map((k) => [k, new Float64Array(N_CLASSES)])) as unknown as Plan;
}

/**
 * Behaviour strategy from a plan. Where a class never reaches a node, its
 * behaviour there is irrelevant to every value and is set uniform.
 */
export function strategyFromPlan(tree: Tree, plan: Plan): Map<number, Float64Array> {
  const n = bvbNodes(tree);
  const so = new Float64Array(N_CLASSES * 2);
  const bo = new Float64Array(N_CLASSES * 3);
  const s3 = new Float64Array(N_CLASSES * 3);
  const b4 = new Float64Array(N_CLASSES * 2);
  const clamp = (x: number) => Math.min(1, Math.max(0, x));
  for (let c = 0; c < N_CLASSES; c++) {
    const open = clamp(plan.sbOpen[c]);
    so[c * 2] = 1 - open;
    so[c * 2 + 1] = open;
    const call = clamp(plan.bbCall[c]);
    const tb = clamp(plan.bb3bet[c]);
    bo[c * 3] = clamp(1 - call - tb);
    bo[c * 3 + 1] = call;
    bo[c * 3 + 2] = tb;
    if (open > 0) {
      const cc = clamp(plan.sbCall3[c] / open);
      const jj = clamp(plan.sbJam[c] / open);
      s3[c * 3] = clamp(1 - cc - jj);
      s3[c * 3 + 1] = cc;
      s3[c * 3 + 2] = jj;
    } else {
      s3[c * 3] = s3[c * 3 + 1] = s3[c * 3 + 2] = 1 / 3;
    }
    if (tb > 0) {
      const cj = clamp(plan.bbCallJam[c] / tb);
      b4[c * 2] = 1 - cj;
      b4[c * 2 + 1] = cj;
    } else {
      b4[c * 2] = b4[c * 2 + 1] = 0.5;
    }
  }
  return new Map([
    [n.sbOpen, so],
    [n.bbVsOpen, bo],
    [n.sbVs3bet, s3],
    [n.bbVs4bet, b4],
  ]);
}

/**
 * Fictitious play over plans: `prev` already averages k-1 responses, `next`
 * is the k-th. k = 1 takes `next` as is.
 */
export function dampPlan(prev: Plan, next: Plan, k: number): Plan {
  if (!(k >= 1)) throw new Error(`k must be >= 1, got ${k}`);
  const out = emptyPlan();
  for (const key of PLAN_KEYS) {
    for (let c = 0; c < N_CLASSES; c++) {
      out[key][c] = (prev[key][c] * (k - 1) + next[key][c]) / k;
    }
  }
  return out;
}

/**
 * The plan the next pass is solved with, from every pass's response so far
 * (`responses[0]` is pass 1's). Response k >= 2 has weight k - 1; pass 1's is
 * dropped as soon as there is another, because it answers EVs solved at 100%
 * vs 100%, which is nobody's range. Equal weights (`dampPlan`, passes 2-4)
 * left that response a third of pass 4's plan.
 *
 * Linear averaging is still a convex combination of plans, so the result is a
 * plan. The stopping rule (`CONVERGENCE`) does not change with the weights.
 */
export function averageResponses(responses: readonly Plan[]): Plan {
  if (responses.length === 0) throw new Error("no responses to average");
  if (responses.length === 1) return dampPlan(responses[0], responses[0], 1);
  const used = responses.slice(1);
  const total = (used.length * (used.length + 1)) / 2;
  const out = emptyPlan();
  used.forEach((r, i) => {
    for (const key of PLAN_KEYS) {
      for (let c = 0; c < N_CLASSES; c++) out[key][c] += (r[key][c] * (i + 1)) / total;
    }
  });
  return out;
}

/** The (unfloored) range each player brings to each subgame. */
export function subgameRanges(plan: Plan): {
  srp: { oop: Float64Array; ip: Float64Array };
  threebet: { oop: Float64Array; ip: Float64Array };
} {
  return {
    srp: { oop: plan.sbOpen, ip: plan.bbCall },
    threebet: { oop: plan.sbCall3, ip: plan.bb3bet },
  };
}

/** The two range files the postflop solver is re-run with, floored. */
export function rangeFilesFor(plan: Plan, floor = FLOOR): RangeFile[] {
  const idx = new Map(CLASSES.map((c, i) => [c, i]));
  const toMap = (xs: Float64Array) =>
    new Map(gridHands().map((h) => [h, Math.max(floor, Math.min(1, xs[idx.get(h)!]))]));
  const r = subgameRanges(plan);
  return [
    { spec: SUBGAMES.srp, ranges: r.srp },
    { spec: SUBGAMES.threebet, ranges: r.threebet },
  ].map(({ spec, ranges }) => ({
    spot: spec.spot,
    oop: formatRangeString(toMap(ranges.oop)),
    ip: formatRangeString(toMap(ranges.ip)),
    pot: spec.pot,
    stack: spec.stack,
  }));
}

/**
 * How far two plans differ: per sequence, the combo-weighted mean |change| in
 * probability, as a % of all hands dealt. A supporting statistic only — it
 * does not vanish at a fixed point where classes are indifferent.
 */
export function planChange(a: Plan, b: Plan): { bySequence: Record<keyof Plan, number>; max: number } {
  const bySequence = {} as Record<keyof Plan, number>;
  let max = 0;
  for (const key of PLAN_KEYS) {
    let s = 0;
    for (let c = 0; c < N_CLASSES; c++) s += PRIOR[c] * Math.abs(a[key][c] - b[key][c]);
    bySequence[key] = 100 * s;
    max = Math.max(max, 100 * s);
  }
  return { bySequence, max };
}

export interface BvbSolve {
  result: CfrResult;
  plan: Plan;
  /** NashConv of the CFR average strategy against the EVs it was solved on. */
  nashConv: NashConvResult;
}

/**
 * The inner fixed point: two-player CFR+ on the blind-battle subtree, with
 * the first fifth of the iterations left out of the average (burn-in).
 *
 * CFR+ and not vanilla CFR because vanilla's AVERAGE strategy left a few
 * near-indifferent all-in decisions oscillating — measured on pass 1 at
 * 20,000 iterations: BB calling a jam with 55 only 40% while calling was
 * 0.19bb better, at a NashConv of just 0.0009bb (those classes carry almost
 * no reach weight, so NashConv barely sees them). CFR+ at 10,000 iterations
 * brings NashConv below 0.00001bb and the worst played-action gap to 1 mbb.
 */
export function solveBvb(
  evs: BvbEvs,
  equity: Float64Array,
  opts: { iterations: number },
): BvbSolve {
  const valuer = bvbValuer(evs, equity);
  const result = solve({
    iterations: opts.iterations,
    valuer,
    subtree: BVB_HISTORY,
    plus: true,
    averageFrom: Math.floor(opts.iterations / 5),
  });
  return {
    result,
    plan: planFromStrategy(result.tree, result.average),
    nashConv: nashConv(result.tree, result.root, result.average, valuer),
  };
}

/** NashConv of an arbitrary plan (e.g. the damped one a pass solved with). */
export function planNashConv(plan: Plan, evs: BvbEvs, equity: Float64Array): NashConvResult {
  const tree = bvbTree();
  const s = strategyFromPlan(tree, plan);
  return nashConv(tree, bvbNodes(tree).sbOpen, s, bvbValuer(evs, equity));
}

/** Plans are stored keyed by class name, full precision, so they diff cleanly. */
export function serialisePlan(plan: Plan): string {
  const o: Record<string, Record<string, number>> = {};
  for (const key of PLAN_KEYS) {
    o[key] = Object.fromEntries(CLASSES.map((c, i) => [c, plan[key][i]]));
  }
  return JSON.stringify(o, null, 1) + "\n";
}

export function parsePlan(text: string): Plan {
  const o = JSON.parse(text) as Record<string, Record<string, number>>;
  const plan = emptyPlan();
  for (const key of PLAN_KEYS) {
    CLASSES.forEach((c, i) => {
      const v = o[key]?.[c];
      if (typeof v !== "number") throw new Error(`plan has no ${key}.${c}`);
      plan[key][i] = v;
    });
  }
  return plan;
}
