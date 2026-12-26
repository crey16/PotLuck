/**
 * The SB-vs-BB blind-battle preflop pack CANDIDATE (M10E, #9).
 *
 *   npx tsx solver/preflop/bvbPack.ts --pass K [--out solver/pack/bvb-sb-bb/preflop.json]
 *
 * Writes the converged pass K of the M10E loop (`m10e.ts`) down in the form a
 * grader would read. It is a CANDIDATE: no catalog row, no /play wiring, no
 * publish. `status: "candidate"` is in the file so nothing can mistake it for
 * a shipped pack.
 *
 * ## What differs from `srp-btn-bb/preflop.json`, and why
 *
 * - **Four decisions, three actions where the tree has them.** The blind
 *   battle has a 3-bet and an all-in 4-bet, so BB can fold, call or raise.
 * - **Frequencies are published.** The BTN slice was a best response to fixed
 *   EVs and therefore pure; this is a two-player CFR equilibrium, which mixes
 *   where a class is indifferent. `freq` is in basis points summing to 10000.
 * - **`se` is per action.** A fold's value is exact (what was posted or bet),
 *   an all-in's comes from the equity table, and only the postflop-priced
 *   actions carry the flop-sampling error. One number per hand could not say
 *   which.
 * - **`reach`**, in basis points: how often the actor holds this class at
 *   this node under the solved strategy. Where it is 0 the node is never
 *   reached with that class and `freq` is the best response to the published
 *   EVs instead of CFR's meaningless uniform default.
 *
 * ## The EV convention (unchanged from srp-btn-bb)
 *
 * Integer milli-big-blinds, NET over the whole hand: blinds are inside it, so
 * SB folding is -500 mbb and BB folding to a jam after 3-betting is -7500.
 * Conditional on reaching the node holding that class, under the solved
 * strategy for every later decision.
 *
 * ## The standard errors
 *
 * Each action's EV is linear in the two root-EV tables once the strategy is
 * fixed, so its sampling error is estimated from that action's value on each
 * flop alone, with the stratified estimator every class mean uses
 * (`evtable.ts stratifiedStandardError`). It is the flop-sampling error only:
 * the all-in equity's own Monte Carlo error (~1 point per matchup, far less
 * against a range) and the model's limits are stated, not measured.
 */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

import { composition } from "../accuracy";
import { stratumOfFlop } from "../flops/build";
import { SUBGAMES, bvbNodes, bvbValuer, loadEquity, solveBvb, type BvbEvs } from "./bvb";
import { CLASSES, N_CLASSES, evaluate } from "./cfr";
import { COMBO_COUNT, stratifiedStandardError, type EvTable } from "./evtable";
import { CFR_ITERATIONS, evsOf, loadPass, passDir } from "./m10e";

export const ROLE_KEYS = ["sb_unopened", "bb_vs_open", "sb_vs_3bet", "bb_vs_jam"] as const;
export type RoleKey = (typeof ROLE_KEYS)[number];

/** Chips -> integer mbb (10 chips = 1bb = 1000 mbb). */
const mbb = (chips: number): number => Math.round(chips * 100);

/**
 * How far below the best action a meaningfully played action may sit before
 * the strategy is called incoherent: 0.1bb, the whole "correct" band. CFR's
 * average converges to indifference, not exactly onto it; the solve's
 * NashConv bounds the aggregate, this bounds each class.
 */
export const COHERENCE_TOL_MBB = 100;
/** "Meaningfully played": at least 10% of the time. */
export const COHERENCE_MIN_FREQ = 1000;

interface ActionSpec {
  code: "f" | "c" | "r";
  label: string;
  kind: "fold" | "call" | "raise" | "allin";
  /** Additional chips put in by this action, in bb. Null for a fold. */
  amount_bb: number | null;
}

/** Fold EVs are exact: what that player had in when they gave up. */
const FOLD_MBB: Record<RoleKey, number> = {
  sb_unopened: -500,
  bb_vs_open: -1000,
  sb_vs_3bet: -2500,
  bb_vs_jam: -7500,
};

const ROLE_SPECS: Record<RoleKey, { position: "SB" | "BB"; facing: string; actions: ActionSpec[] }> = {
  sb_unopened: {
    position: "SB",
    facing: "folded_to_sb",
    actions: [
      { code: "f", label: "Fold", kind: "fold", amount_bb: null },
      { code: "r", label: "Raise to 2.5bb", kind: "raise", amount_bb: 2 },
    ],
  },
  bb_vs_open: {
    position: "BB",
    facing: "sb_open_2.5bb",
    actions: [
      { code: "f", label: "Fold", kind: "fold", amount_bb: null },
      { code: "c", label: "Call", kind: "call", amount_bb: 1.5 },
      { code: "r", label: "Raise to 7.5bb", kind: "raise", amount_bb: 6.5 },
    ],
  },
  sb_vs_3bet: {
    position: "SB",
    facing: "bb_3bet_7.5bb",
    actions: [
      { code: "f", label: "Fold", kind: "fold", amount_bb: null },
      { code: "c", label: "Call", kind: "call", amount_bb: 5 },
      { code: "r", label: "All-in 100bb", kind: "allin", amount_bb: 97.5 },
    ],
  },
  bb_vs_jam: {
    position: "BB",
    facing: "sb_allin_100bb",
    actions: [
      { code: "f", label: "Fold", kind: "fold", amount_bb: null },
      { code: "c", label: "Call", kind: "call", amount_bb: 92.5 },
    ],
  },
};

export interface HandEntry {
  /** Basis points per action, summing to exactly 10000. */
  freq: number[];
  /** Net mbb per action over the whole hand. */
  ev: number[];
  /** Flop-sampling standard error per action, mbb. 0 for exact values. */
  se: number[];
  /** Basis points: how often the actor reaches this node holding this class. */
  reach: number;
}

export interface BvbRole {
  position: "SB" | "BB";
  facing: string;
  history: string;
  actions: ActionSpec[];
  hands: Record<string, HandEntry>;
}

export interface SubgameProvenance {
  spot: string;
  pot_chips: number;
  stack_chips: number;
  flops: string[];
  [k: string]: unknown;
}

export interface BvbPack {
  spot: "bvb-sb-bb";
  kind: "preflop-ev";
  status: "candidate";
  format_version: 2;
  ev_unit: "mbb";
  freq_unit: "basis-points";
  hand_index: "class169";
  provenance: {
    subgames: { srp: SubgameProvenance; threebet: SubgameProvenance };
    [k: string]: unknown;
  };
  precision: Record<string, unknown>;
  model: Record<string, unknown>;
  roles: Record<RoleKey, BvbRole>;
}

/** Largest-remainder rounding of probabilities to integers summing to `total`. */
export function roundToTotal(ps: readonly number[], total = 10000): number[] {
  const raw = ps.map((p) => Math.max(0, p) * total);
  const sum = raw.reduce((a, b) => a + b, 0);
  const scaled = sum > 0 ? raw.map((x) => (x * total) / sum) : raw.map(() => total / raw.length);
  const floor = scaled.map(Math.floor);
  let rest = total - floor.reduce((a, b) => a + b, 0);
  const order = scaled.map((x, i) => [x - Math.floor(x), i] as const).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  for (const [, i] of order) {
    if (rest <= 0) break;
    floor[i]++;
    rest--;
  }
  return floor;
}

export interface AssembleInput {
  /** The pooled class EVs of the converged pass. */
  evs: BvbEvs;
  /** The same, one flop at a time, aligned with `flops`. For the SEs. */
  perFlop: BvbEvs[];
  flops: string[];
  flopWeights: number[];
  strata: ReadonlyMap<string, string>;
  equity: Float64Array;
  iterations: number;
  provenance: Record<string, unknown>;
  subgameProvenance?: { srp: Record<string, unknown>; threebet: Record<string, unknown> };
}

export function assemblePack(input: AssembleInput): BvbPack {
  const solved = solveBvb(input.evs, input.equity, { iterations: input.iterations });
  const { tree, root, average } = solved.result;
  const valuer = bvbValuer(input.evs, input.equity);
  const ev = evaluate(tree, root, average, valuer);
  // Per-flop action values under the SAME strategy: the strategy is held
  // fixed and only the EV tables vary, which is what the SE is about.
  const perFlop = input.perFlop.map((e) => evaluate(tree, root, average, bvbValuer(e, input.equity)));

  const nodes = bvbNodes(tree);
  const nodeOf: Record<RoleKey, number> = {
    sb_unopened: nodes.sbOpen,
    bb_vs_open: nodes.bbVsOpen,
    sb_vs_3bet: nodes.sbVs3bet,
    bb_vs_jam: nodes.bbVs4bet,
  };

  const roles = {} as Record<RoleKey, BvbRole>;
  const contestedSe: number[] = [];
  for (const key of ROLE_KEYS) {
    const id = nodeOf[key];
    const node = tree.nodes[id];
    if (node.kind !== "decision") throw new Error(`${key} is not a decision`);
    const spec = ROLE_SPECS[key];
    if (node.actions.join("") !== spec.actions.map((a) => a.code).join("")) {
      throw new Error(`${key}: tree actions ${node.actions} disagree with the pack's`);
    }
    const nA = node.actions.length;
    const e = ev.nodes.get(id)!;
    const avg = average.get(id)!;
    const reachArr = e.reach[spec.position];
    const hands: Record<string, HandEntry> = {};
    CLASSES.forEach((cls, c) => {
      const values = Array.from({ length: nA }, (_, a) => e.actionValues[c * nA + a]);
      const se = values.map((_, a) =>
        stratifiedStandardError(
          perFlop.map((pf) => pf.nodes.get(id)!.actionValues[c * nA + a]),
          input.flops,
          input.flopWeights,
          input.strata,
        ),
      );
      const reached = reachArr[c] > 1e-9;
      let probs = Array.from({ length: nA }, (_, a) => avg[c * nA + a]);
      if (!reached) {
        // Never reached with this class: CFR's average is a uniform default
        // here, which means nothing. Publish the best response instead.
        const best = values.indexOf(Math.max(...values));
        probs = probs.map((_, a) => (a === best ? 1 : 0));
      }
      const seM = se.map((x) => (x < 1e-9 ? 0 : mbb(x)));
      for (let a = 0; a < nA; a++) if (spec.actions[a].code !== "f" && seM[a] > 0) contestedSe.push(seM[a]);
      hands[cls] = {
        freq: roundToTotal(probs),
        ev: values.map(mbb),
        se: seM,
        reach: Math.round(Math.min(1, reachArr[c]) * 10000),
      };
    });
    roles[key] = { position: spec.position, facing: spec.facing, history: node.history, actions: spec.actions, hands };
  }

  contestedSe.sort((a, b) => a - b);
  const q = (p: number) => contestedSe[Math.min(contestedSe.length - 1, Math.floor(contestedSe.length * p))] ?? 0;

  return {
    spot: "bvb-sb-bb",
    kind: "preflop-ev",
    status: "candidate",
    format_version: 2,
    ev_unit: "mbb",
    freq_unit: "basis-points",
    hand_index: "class169",
    provenance: {
      method:
        "postflop root EVs (b-inary/postflop-solver, AGPL-3.0) for the two blind-battle subgames + " +
        "all-in equity -> two-player CFR on the SB-vs-BB subtree -> ranges re-solved postflop, " +
        "damped by fictitious play over realization plans, until the stopping rule fired",
      cfr_iterations: input.iterations,
      cfr_nashconv_mbb: Math.round(solved.nashConv.total * 100 * 1000) / 1000,
      allin_equity: "solver/preflop/equity-169.json (169x169 Monte Carlo, 2000 samples per pair)",
      ...input.provenance,
      subgames: {
        srp: {
          spot: SUBGAMES.srp.spot,
          pot_chips: SUBGAMES.srp.pot,
          stack_chips: SUBGAMES.srp.stack,
          flops: [...input.flops],
          ...(input.subgameProvenance?.srp ?? {}),
        },
        threebet: {
          spot: SUBGAMES.threebet.spot,
          pot_chips: SUBGAMES.threebet.pot,
          stack_chips: SUBGAMES.threebet.stack,
          flops: [...input.flops],
          ...(input.subgameProvenance?.threebet ?? {}),
        },
      },
    },
    precision: {
      basis: "stratified flop-sampling standard error of each action's EV, strategy held fixed",
      contested_median_se_mbb: q(0.5),
      contested_p90_se_mbb: q(0.9),
      contested_max_se_mbb: contestedSe.at(-1) ?? 0,
      note:
        "se is per action. Folds are exact (se 0); the all-in's value comes from the equity table " +
        "(its Monte Carlo error is not in se). An action within se of the best is indistinguishable " +
        "from best at this flop sample and must not be graded as a mistake. The 3-bet-pot EVs are " +
        "coarse: their class SE is about three times the single-raised pot's.",
    },
    model: {
      stack_bb: 100,
      blinds_bb: [0.5, 1],
      ante_bb: 0,
      rake: "none",
      scope: "Folded to the small blind only: SB vs BB.",
      excludes: [
        "SB cannot limp; open size is 2.5bb only.",
        "BB's 3-bet is 7.5bb only; SB's 4-bet is all-in only, so a called 4-bet never sees a flop.",
        "One bet size per postflop street, as in every pack (b-inary/postflop-solver tree in solver/src).",
        "Cross-player card removal is ignored at the 169-class level (cfr.ts header).",
        "25 stratified flops: per-class EVs carry the standard errors published here.",
      ],
    },
    roles,
  };
}

const CARD_RE = /^[2-9TJQKA][cdhs]$/;
function legalFlop(f: string): boolean {
  if (f.length !== 6) return false;
  const cards = [f.slice(0, 2), f.slice(2, 4), f.slice(4, 6)];
  return cards.every((c) => CARD_RE.test(c)) && new Set(cards).size === 3;
}

/** Every problem with a pack, as human-readable lines. Empty means valid. */
export function validateBvbPack(p: BvbPack): string[] {
  const errs: string[] = [];
  if (p.status !== "candidate") errs.push(`status is ${p.status}, expected candidate`);
  for (const key of ["srp", "threebet"] as const) {
    const sg = p.provenance?.subgames?.[key];
    if (!sg) {
      errs.push(`provenance has no ${key} subgame`);
      continue;
    }
    for (const f of sg.flops) if (!legalFlop(f)) errs.push(`${key}: illegal flop ${f}`);
    if (new Set(sg.flops).size !== sg.flops.length) errs.push(`${key}: duplicate flops`);
  }
  const keys = Object.keys(p.roles ?? {});
  if (keys.join() !== ROLE_KEYS.join()) errs.push(`roles are ${keys}, expected ${ROLE_KEYS}`);
  const classSet = new Set(CLASSES);
  for (const key of ROLE_KEYS) {
    const role = p.roles?.[key];
    if (!role) continue;
    const nA = role.actions.length;
    const f = role.actions.findIndex((a) => a.code === "f");
    for (const cls of CLASSES) if (!(cls in role.hands)) errs.push(`${key}: missing class ${cls}`);
    for (const [cls, h] of Object.entries(role.hands)) {
      const at = `${key} ${cls}`;
      if (!classSet.has(cls)) {
        errs.push(`${at}: not a legal hand class`);
        continue;
      }
      if (h.freq.length !== nA || h.ev.length !== nA || h.se.length !== nA) {
        errs.push(`${at}: vector lengths do not match ${nA} actions`);
        continue;
      }
      if (!h.freq.every((x) => Number.isInteger(x) && x >= 0)) errs.push(`${at}: freq not non-negative integers`);
      const sum = h.freq.reduce((a, b) => a + b, 0);
      if (sum !== 10000) errs.push(`${at}: freq sum ${sum}, expected 10000`);
      if (!h.ev.every((x) => Number.isInteger(x) && Math.abs(x) <= 100000)) {
        errs.push(`${at}: ev not integers within one 100bb stack`);
      }
      if (!h.se.every((x) => Number.isInteger(x) && x >= 0)) errs.push(`${at}: se not non-negative integers`);
      if (!(Number.isInteger(h.reach) && h.reach >= 0 && h.reach <= 10000)) errs.push(`${at}: reach out of range`);
      if (f >= 0 && h.ev[f] !== FOLD_MBB[key]) {
        errs.push(`${at}: fold EV ${h.ev[f]}, expected exactly ${FOLD_MBB[key]}`);
      }
      if (f >= 0 && h.se[f] !== 0) errs.push(`${at}: a fold is exact but carries se ${h.se[f]}`);
      // Coherence: nothing played meaningfully may be clearly worse than best.
      const best = Math.max(...h.ev);
      for (let a = 0; a < nA; a++) {
        if (h.freq[a] >= COHERENCE_MIN_FREQ && best - h.ev[a] > COHERENCE_TOL_MBB) {
          errs.push(
            `${at}: incoherent — ${role.actions[a].code} played ${h.freq[a] / 100}% ` +
              `at ${best - h.ev[a]} mbb below the best action`,
          );
        }
      }
    }
  }
  return errs;
}

// ---------------------------------------------------------------------------
// CLI: build the candidate from a converged pass.
// ---------------------------------------------------------------------------

function perFlopEvs(t: { srp: EvTable; threebet: EvTable }): BvbEvs[] {
  return t.srp.flops.map((flop, i) => {
    const j = t.threebet.flops.indexOf(flop);
    if (j < 0) throw new Error(`${flop} solved for the srp but not the 3-bet pot`);
    const mk = (table: EvTable, k: number) => {
      const m = (p: 0 | 1) => {
        const cm = table.flopClassMean(p, k);
        return Float64Array.from(CLASSES, (c) => {
          const v = cm.get(c);
          if (v === undefined) throw new Error(`${flop}: no EV for ${c}`);
          return v;
        });
      };
      return { oop: m(0), ip: m(1) };
    };
    return { srp: mk(t.srp, i), threebet: mk(t.threebet, j) };
  });
}

if (process.argv[1]?.endsWith("bvbPack.ts")) {
  const argv = process.argv.slice(2);
  const flag = (name: string) => {
    const i = argv.indexOf(`--${name}`);
    return i >= 0 ? argv[i + 1] : undefined;
  };
  const pass = Number(flag("pass"));
  const out = flag("out") ?? new URL("../pack/bvb-sb-bb/preflop.json", import.meta.url).pathname;
  if (!Number.isInteger(pass) || pass < 2) {
    console.error("usage: bvbPack.ts --pass K   (K >= 2: pass 1 is never a candidate)");
    process.exit(2);
  }
  const metricsPath = join(passDir(pass), "metrics.json");
  if (!existsSync(metricsPath)) throw new Error(`no ${metricsPath}: run m10e.ts step --pass ${pass} first`);
  const metrics = JSON.parse(readFileSync(metricsPath, "utf8")) as { converged: boolean };
  if (!metrics.converged) {
    console.error(`pass ${pass} did not meet the stopping rule — refusing to build a candidate`);
    process.exit(1);
  }
  const tables = loadPass(pass);
  for (const [key, t] of Object.entries(tables)) {
    const comp = composition(t.flops, t.flopWeights);
    if (!comp.ok) throw new Error(`${key}: composition deviation ${comp.totalDeviation} — FAIL`);
    for (const p of [0, 1] as const) {
      if (t.coverage(p) !== COMBO_COUNT) throw new Error(`${key}: coverage ${t.coverage(p)}`);
    }
  }
  const strataOf = (t: EvTable) => new Map(t.flops.map((f) => [f, stratumOfFlop(f)]));
  const classSe = (t: EvTable) => {
    const xs = [0, 1].flatMap((p) => [...t.classStandardError(p as 0 | 1, strataOf(t)).values()]).sort((a, b) => a - b);
    return { median: mbb(xs[Math.floor(xs.length / 2)]), max: mbb(xs.at(-1)!) };
  };
  const history = [];
  for (let k = 1; k <= pass; k++) history.push(JSON.parse(readFileSync(join(passDir(k), "metrics.json"), "utf8")));
  const sub = (t: EvTable, dir: string) => ({
    ev_dir: dir,
    flop_set: "solver/flops/set-25.json (texture-weighted, stratified)",
    flop_weights: t.flopWeights.map((w) => +w.toFixed(6)),
    composition_deviation: +composition(t.flops, t.flopWeights).totalDeviation.toFixed(4),
    coverage_combos: { SB: t.coverage(0), BB: t.coverage(1) },
    median_class_se_mbb: classSe(t).median,
    max_class_se_mbb: classSe(t).max,
  });
  const pack = assemblePack({
    evs: evsOf(tables),
    perFlop: perFlopEvs(tables),
    flops: tables.srp.flops,
    flopWeights: tables.srp.flopWeights,
    strata: strataOf(tables.srp),
    equity: loadEquity(),
    iterations: CFR_ITERATIONS,
    provenance: {
      pass,
      passes: history.map((m) => ({
        pass: m.pass,
        strategy: m.strategy,
        inner_nashconv_bb: m.inner_nashconv_bb,
        conservation_gap_bb: m.conservation_gap_bb,
        solved_plan_nashconv_bb: m.solved_plan_nashconv_bb ?? null,
        solved_plan_nashconv_se_bb: m.solved_plan_nashconv_se_bb ?? null,
        stability_ratio: m.stability
          ? { srp: m.stability.srp.ratio, threebet: m.stability.threebet.ratio }
          : null,
        converged: m.converged,
      })),
    },
    subgameProvenance: {
      srp: sub(tables.srp, `solver/out-m10e/pass-${pass}/ev/${SUBGAMES.srp.spot}`),
      threebet: sub(tables.threebet, `solver/out-m10e/pass-${pass}/ev/${SUBGAMES.threebet.spot}`),
    },
  });
  const errs = validateBvbPack(pack);
  if (errs.length) {
    console.error(`pack INVALID (${errs.length} problems):\n` + errs.slice(0, 40).join("\n"));
    process.exit(1);
  }
  if (!existsSync(dirname(out))) throw new Error(`${dirname(out)} does not exist`);
  writeFileSync(out, JSON.stringify(pack) + "\n");
  console.log(`candidate -> ${out} (valid; ${N_CLASSES} classes x 4 decisions)`);
  console.log(JSON.stringify(pack.precision));
}
