/**
 * The M10E blind-battle loop, one pass at a time (#9).
 *
 *   npx tsx solver/preflop/m10e.ts step --pass K
 *
 * Reads pass K's postflop EVs (pass 1 = the M8.7F `solver/ev-strat/` solve at
 * 100% vs 100%; pass K>1 = `solver/out-m10e/pass-K/ev/`), solves the
 * blind-battle preflop subtree on them, measures convergence, and either
 * declares the loop converged (exit 10) or writes pass K+1's plan and range
 * files (exit 0) for `run-subgames.sh` to re-solve.
 *
 * `run-m10e.sh` drives it detached. Every number this prints is also written
 * to `out-m10e/pass-K/metrics.json`, so a pass can be audited after the fact
 * without re-running anything.
 *
 * WHAT EACH METRIC IS (see bvb.ts `CONVERGENCE` for the stopping rule):
 * - `inner_nashconv_bb`: how converged the CFR solve of THIS pass is.
 * - `solved_plan_nashconv_bb` (+ jackknife SE): the plan the pass-K subgames
 *   were solved WITH, priced on the EVs they produced. The fixed-point test.
 * - `stability_ratio`: accuracy.ts's EV movement since pass K-1 / class SE.
 * - `conservation_gap_bb`: SB value + BB value. The subtree is zero-sum, so
 *   this is zero when the EVs are consistent with the ranges being played;
 *   pass 1's 100%-range EVs are not, and the gap measures by how much.
 * - `plan_change_pct`: supporting only; indifferent classes move forever.
 */
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { stability } from "../accuracy";
import { stratumOfFlop } from "../flops/build";
import {
  SUBGAMES,
  averageResponses,
  classEv,
  isConverged,
  loadEquity,
  parsePlan,
  planChange,
  planNashConv,
  rangeFilesFor,
  serialisePlan,
  solveBvb,
  type BvbEvs,
  type ClassEv,
  type Plan,
} from "./bvb";
import { CLASSES } from "./cfr";
import { loadEvTable, loadFlopWeights, type EvTable } from "./evtable";
import { serialiseRangeFile } from "./rangeUpdate";

export const SOLVER = new URL("..", import.meta.url).pathname;
/** Overridable only so the step logic can be exercised against a scratch copy. */
export const OUT = process.env.M10E_OUT ?? join(SOLVER, "out-m10e");
export const FLOP_SET = join(SOLVER, "flops/set-25.json");
/** CFR+ iterations per pass: NashConv < 0.00001bb on pass 1, ~15s. */
export const CFR_ITERATIONS = 10000;

export const evDir = (pass: number, spot: string): string =>
  pass === 1 ? join(SOLVER, "ev-strat", spot) : join(OUT, `pass-${pass}`, "ev", spot);
export const passDir = (pass: number): string => join(OUT, `pass-${pass}`);

/** Load one subgame, refusing a partial batch (docs/14's partial-batch rule). */
export function loadSubgame(pass: number, spot: string): EvTable {
  const weights = loadFlopWeights(FLOP_SET);
  const dir = evDir(pass, spot);
  const n = existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith(".ev.json")).length : 0;
  if (n !== weights.size) {
    throw new Error(`${dir}: ${n}/${weights.size} flops solved — a partial batch is never read`);
  }
  const table = loadEvTable(dir, weights);
  const missing = [...weights.keys()].filter((f) => !table.flops.includes(f));
  if (missing.length) throw new Error(`${dir}: missing ${missing.join(", ")}`);
  return table;
}

export interface PassTables {
  srp: EvTable;
  threebet: EvTable;
}

export function loadPass(pass: number): PassTables {
  return { srp: loadSubgame(pass, SUBGAMES.srp.spot), threebet: loadSubgame(pass, SUBGAMES.threebet.spot) };
}

export function evsOf(t: PassTables): BvbEvs {
  return { srp: classEv(t.srp, SUBGAMES.srp), threebet: classEv(t.threebet, SUBGAMES.threebet) };
}

/** Class EVs with one flop left out of BOTH subgames (same 25 boards). */
export function evsSkipping(t: PassTables, flop: string): BvbEvs {
  const mk = (table: EvTable): ClassEv => {
    const i = table.flops.indexOf(flop);
    const m = (p: 0 | 1) => {
      const cm = table.classMean(p, i);
      return Float64Array.from(CLASSES, (c) => cm.get(c)!);
    };
    return { oop: m(0), ip: m(1) };
  };
  return { srp: mk(t.srp), threebet: mk(t.threebet) };
}

/** Leave-one-flop-out jackknife SE of a statistic of the EV tables. */
export function jackknife(t: PassTables, stat: (evs: BvbEvs) => number): number {
  const flops = t.srp.flops;
  const xs = flops.map((f) => stat(evsSkipping(t, f)));
  const n = xs.length;
  const mean = xs.reduce((a, b) => a + b, 0) / n;
  const ss = xs.reduce((a, b) => a + (b - mean) * (b - mean), 0);
  return Math.sqrt(((n - 1) / n) * ss);
}

const strataOf = (t: EvTable) => new Map(t.flops.map((f) => [f, stratumOfFlop(f)]));
const bb = (chips: number) => chips / 10;
const pct = (plan: Plan, key: keyof Plan) => {
  // Combo-weighted share of all hands dealt.
  let s = 0;
  CLASSES.forEach((c, i) => {
    const n = c.length === 2 ? 6 : c.endsWith("s") ? 4 : 12;
    s += (n / 1326) * plan[key][i];
  });
  return +(100 * s).toFixed(2);
};
const summary = (plan: Plan) => ({
  sb_open: pct(plan, "sbOpen"),
  sb_open_call_3bet: pct(plan, "sbCall3"),
  sb_open_jam: pct(plan, "sbJam"),
  bb_flat: pct(plan, "bbCall"),
  bb_3bet: pct(plan, "bb3bet"),
  bb_3bet_call_jam: pct(plan, "bbCallJam"),
});

/**
 * Write a pass's plan and range files, unless any of its flops is already
 * solved: EVs are only meaningful next to the ranges that produced them, so
 * those files are then history and are left alone. Returns whether it wrote.
 */
export function writeNextPass(dir: string, plan: Plan): boolean {
  const solved = Object.values(SUBGAMES).some(({ spot }) => {
    const ev = join(dir, "ev", spot);
    return existsSync(ev) && readdirSync(ev).some((f) => f.endsWith(".ev.json"));
  });
  if (solved) return false;
  mkdirSync(join(dir, "subgames"), { recursive: true });
  writeFileSync(join(dir, "plan.json"), serialisePlan(plan));
  for (const f of rangeFilesFor(plan)) {
    writeFileSync(join(dir, "subgames", `${f.spot}.json`), serialiseRangeFile(f));
  }
  return true;
}

function step(pass: number): number {
  const t0 = Date.now();
  const equity = loadEquity();
  const tables = loadPass(pass);
  const evs = evsOf(tables);
  const solved = solveBvb(evs, equity, { iterations: CFR_ITERATIONS });
  const br = solved.plan;
  const value = solved.nashConv.value;

  const metrics: Record<string, unknown> = {
    pass,
    at: new Date().toISOString(),
    cfr_iterations: CFR_ITERATIONS,
    inner_nashconv_bb: bb(solved.nashConv.total),
    conservation_gap_bb: bb((value.SB ?? 0) + (value.BB ?? 0)),
    value_bb: { SB: bb(value.SB ?? 0), BB: bb(value.BB ?? 0) },
    exploitability_pct_pot_median: {
      srp: null as number | null,
      threebet: null as number | null,
    },
    strategy: summary(br),
  };

  let prevPlan: Plan | undefined;
  let stab: { srp: number; threebet: number } | null = null;
  let solvedNc = Number.POSITIVE_INFINITY;
  if (pass > 1) {
    prevPlan = parsePlan(readFileSync(join(passDir(pass), "plan.json"), "utf8"));
    const nc = planNashConv(prevPlan, evs, equity);
    solvedNc = bb(nc.total);
    const se = bb(jackknife(tables, (e) => planNashConv(prevPlan!, e, equity).total));
    const before = loadPass(pass - 1);
    const s1 = stability(before.srp, tables.srp, strataOf(tables.srp));
    const s2 = stability(before.threebet, tables.threebet, strataOf(tables.threebet));
    stab = { srp: s1.ratioToNoise, threebet: s2.ratioToNoise };
    metrics.solved_plan = summary(prevPlan);
    metrics.solved_plan_nashconv_bb = solvedNc;
    metrics.solved_plan_nashconv_se_bb = se;
    metrics.solved_plan_nashconv_by_player_bb = { SB: bb(nc.byPlayer.SB ?? 0), BB: bb(nc.byPlayer.BB ?? 0) };
    metrics.stability = {
      srp: { median_delta_bb: s1.medianDelta, p90_delta_bb: s1.p90Delta, max_delta_bb: s1.maxDelta, ratio: s1.ratioToNoise },
      threebet: { median_delta_bb: s2.medianDelta, p90_delta_bb: s2.p90Delta, max_delta_bb: s2.maxDelta, ratio: s2.ratioToNoise },
    };
    metrics.plan_change_pct = planChange(prevPlan, br);
  }

  // Exploitability of the postflop solves themselves, from the files.
  for (const key of ["srp", "threebet"] as const) {
    const dir = evDir(pass, SUBGAMES[key].spot);
    const xs = readdirSync(dir)
      .filter((f) => f.endsWith(".ev.json"))
      .map((f) => {
        const d = JSON.parse(readFileSync(join(dir, f), "utf8")) as { exploitability: number; pot: number };
        return (100 * d.exploitability) / d.pot;
      })
      .sort((a, b) => a - b);
    (metrics.exploitability_pct_pot_median as Record<string, number>)[key] = +xs[Math.floor(xs.length / 2)].toFixed(3);
  }

  const converged = isConverged({ stability: stab, nashConvBb: solvedNc });
  metrics.converged = converged;
  metrics.seconds = (Date.now() - t0) / 1000;

  mkdirSync(passDir(pass), { recursive: true });
  writeFileSync(join(passDir(pass), "metrics.json"), JSON.stringify(metrics, null, 2) + "\n");
  writeFileSync(join(passDir(pass), "cfr-plan.json"), serialisePlan(br));
  console.log(JSON.stringify(metrics, null, 2));

  if (converged) {
    console.log(`m10e: CONVERGED at pass ${pass}`);
    return 10;
  }

  // Pass K+1 solves with the linear average of the responses (see bvb.ts).
  const earlier = Array.from({ length: pass - 1 }, (_, i) =>
    parsePlan(readFileSync(join(passDir(i + 1), "cfr-plan.json"), "utf8")),
  );
  const next = averageResponses([...earlier, br]);
  const nd = passDir(pass + 1);
  if (!writeNextPass(nd, next)) {
    console.log(`m10e: pass ${pass + 1} already has solved flops; kept the plan they were solved with`);
    return 0;
  }
  console.log(`m10e: pass ${pass + 1} prepared in ${nd} (linear average, pass 1 dropped)`);
  console.log(`m10e: pass ${pass + 1} plan ${JSON.stringify(summary(next))}`);
  return 0;
}

if (process.argv[1]?.endsWith("m10e.ts")) {
  const argv = process.argv.slice(2);
  const flag = (name: string) => {
    const i = argv.indexOf(`--${name}`);
    return i >= 0 ? argv[i + 1] : undefined;
  };
  if (argv[0] === "step") {
    const pass = Number(flag("pass"));
    if (!Number.isInteger(pass) || pass < 1) {
      console.error("usage: m10e.ts step --pass K");
      process.exit(2);
    }
    process.exit(step(pass));
  }
  console.error("usage: npx tsx solver/preflop/m10e.ts step --pass K");
  process.exit(2);
}
