/**
 * The SB-vs-BB blind-battle range-update driver (M10E, #9).
 *
 * Every test here pins arithmetic that would be invisible in the output if it
 * were wrong: the subgame each terminal is priced from, the chips each player
 * has in, how a strategy turns into the two ranges the postflop solver is
 * re-run with, and the stopping rule.
 */
import { strict as assert } from "node:assert";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

import { CLASSES, N_CLASSES, PRIOR, subtreeNodes } from "./cfr";
import {
  BVB_HISTORY,
  CONVERGENCE,
  SUBGAMES,
  bvbNodes,
  bvbTree,
  bvbValuer,
  classEv,
  PLAN_KEYS,
  averageResponses,
  dampPlan,
  isConverged,
  loadEquity,
  planChange,
  planFromStrategy,
  rangeFilesFor,
  solveBvb,
  strategyFromPlan,
  subgameRanges,
  type BvbEvs,
  type Plan,
} from "./bvb";
import { loadEvTable, loadFlopWeights, type EvTable } from "./evtable";
import { gridHands, parseRangeString } from "./rangeUpdate";

const REPO = new URL("../..", import.meta.url).pathname;
const EQUITY = loadEquity();

/** Synthetic postflop EVs: share of the pot by a smooth strength curve. */
function syntheticEvs(): BvbEvs {
  const share = (c: number, pot: number) => pot * (0.5 + 0.35 * Math.tanh((84 - c) / 50));
  const mk = (pot: number) => ({
    oop: Float64Array.from({ length: N_CLASSES }, (_, c) => share(c, pot) * 0.95),
    ip: Float64Array.from({ length: N_CLASSES }, (_, c) => share(c, pot)),
  });
  return { srp: mk(SUBGAMES.srp.pot), threebet: mk(SUBGAMES.threebet.pot) };
}

test("the blind battle reaches exactly the two solved subgames, plus an all-in", () => {
  const tree = bvbTree();
  const root = bvbNodes(tree).sbOpen;
  const terminals = subtreeNodes(tree, root)
    .map((i) => tree.nodes[i])
    .filter((n) => n.kind === "terminal");
  const subgames = new Set(
    terminals.flatMap((n) => (n.kind === "terminal" && n.terminal.subgame ? [n.terminal.subgame] : [])),
  );
  assert.deepEqual([...subgames].sort(), [SUBGAMES.srp.spot, SUBGAMES.threebet.spot].sort());
  for (const n of terminals) {
    if (n.kind !== "terminal" || n.terminal.kind !== "postflop") continue;
    // SB is out of position postflop despite acting first preflop.
    assert.equal(n.terminal.oop, "SB");
    assert.equal(n.terminal.ip, "BB");
    const cfg = n.terminal.subgame === SUBGAMES.srp.spot ? SUBGAMES.srp : SUBGAMES.threebet;
    assert.equal(n.terminal.contrib.SB + n.terminal.contrib.BB, cfg.pot, "no dead money in a blind battle");
    assert.equal(1000 - n.terminal.contrib.SB, cfg.stack);
  }
  assert.ok(terminals.some((n) => n.kind === "terminal" && n.terminal.kind === "allin"));
});

test("the subgame configs on disk are the ones the driver prices from", () => {
  for (const cfg of [SUBGAMES.srp, SUBGAMES.threebet]) {
    const path = `${REPO}solver/subgames-m87f/${cfg.spot}.json`;
    const d = JSON.parse(readFileSync(path, "utf8"));
    assert.equal(d.pot, cfg.pot);
    assert.equal(d.stack, cfg.stack);
    assert.equal(d.oopPos, "SB");
    assert.equal(d.ipPos, "BB");
  }
});

test("the valuer nets every terminal against what each player put in", () => {
  const evs = syntheticEvs();
  const v = bvbValuer(evs, EQUITY);
  const tree = bvbTree();
  const nodes = bvbNodes(tree);
  const child = (id: number, a: string) => {
    const n = tree.nodes[id];
    if (n.kind !== "decision") throw new Error("not a decision");
    return tree.nodes[n.children[a]];
  };
  const term = (id: number, a: string) => {
    const n = child(id, a);
    if (n.kind !== "terminal") throw new Error("not a terminal");
    return n.terminal;
  };
  // SB folds: loses the 5 posted, BB wins them.
  assert.equal(v(term(nodes.sbOpen, "f"), "SB", 0), -5);
  assert.equal(v(term(nodes.sbOpen, "f"), "BB", 0), 5);
  // BB folds to the open: SB wins BB's 10.
  assert.equal(v(term(nodes.bbVsOpen, "f"), "SB", 7), 10);
  assert.equal(v(term(nodes.bbVsOpen, "f"), "BB", 7), -10);
  // Called open: share of the 50-chip pot minus the 25 each put in.
  const aa = CLASSES.indexOf("AA");
  assert.ok(Math.abs(v(term(nodes.bbVsOpen, "c"), "SB", aa) - (evs.srp.oop[aa] - 25)) < 1e-12);
  assert.ok(Math.abs(v(term(nodes.bbVsOpen, "c"), "BB", aa) - (evs.srp.ip[aa] - 25)) < 1e-12);
  // Called 3-bet: the 150-chip pot, 75 each.
  assert.ok(Math.abs(v(term(nodes.sbVs3bet, "c"), "SB", aa) - (evs.threebet.oop[aa] - 75)) < 1e-12);
  // SB folds to the 3-bet: loses 25; BB wins them.
  assert.equal(v(term(nodes.sbVs3bet, "f"), "SB", 0), -25);
  assert.equal(v(term(nodes.sbVs3bet, "f"), "BB", 0), 25);
  // BB folds to the 4-bet jam: loses the 75 3-bet.
  assert.equal(v(term(nodes.bbVs4bet, "f"), "BB", 0), -75);
  // Called jam vs a range that is all KK: AA's equity times 2000, minus 1000.
  const kk = CLASSES.indexOf("KK");
  const opp = new Float64Array(N_CLASSES);
  opp[kk] = 1;
  const allin = term(nodes.bbVs4bet, "c");
  assert.equal(allin.kind, "allin");
  const got = v(allin, "SB", aa, opp);
  assert.ok(Math.abs(got - (EQUITY[aa * N_CLASSES + kk] * 2000 - 1000)) < 1e-9);
  assert.ok(got > 500, `AA vs KK all-in should win ~64% of 2000, got ${got}`);
});

test("the valuer refuses a subgame it has no EVs for", () => {
  const v = bvbValuer(syntheticEvs(), EQUITY);
  const fake = {
    kind: "postflop" as const,
    contrib: { UTG: 0, HJ: 0, CO: 25, BTN: 0, SB: 0, BB: 25 },
    live: ["CO", "BB"] as ("CO" | "BB")[],
    subgame: "l1-bb-co-p55-s975",
  };
  assert.throws(() => v(fake, "BB", 0), /no EVs/);
});

test("the equity table is complete and symmetric to sampling error", () => {
  assert.equal(EQUITY.length, N_CLASSES * N_CLASSES);
  const aa = CLASSES.indexOf("AA");
  const kk = CLASSES.indexOf("KK");
  assert.ok(Math.abs(EQUITY[aa * N_CLASSES + kk] + EQUITY[kk * N_CLASSES + aa] - 1) < 0.03);
  for (const x of EQUITY) assert.ok(x >= 0 && x <= 1);
});

/** A strategy with distinct numbers everywhere, to catch index mix-ups. */
function lumpyStrategy() {
  const tree = bvbTree();
  const n = bvbNodes(tree);
  const s = new Map<number, Float64Array>();
  const fill = (id: number, k: number, seed: number) => {
    const a = new Float64Array(N_CLASSES * k);
    for (let c = 0; c < N_CLASSES; c++) {
      let sum = 0;
      for (let j = 0; j < k; j++) {
        a[c * k + j] = 1 + ((c * 7 + j * 13 + seed) % 11);
        sum += a[c * k + j];
      }
      for (let j = 0; j < k; j++) a[c * k + j] /= sum;
    }
    s.set(id, a);
  };
  fill(n.sbOpen, 2, 1);
  fill(n.bbVsOpen, 3, 2);
  fill(n.sbVs3bet, 3, 3);
  fill(n.bbVs4bet, 2, 4);
  return { tree, n, s };
}

test("a strategy becomes a realization plan and back without loss", () => {
  const { tree, n, s } = lumpyStrategy();
  const plan = planFromStrategy(tree, s);
  for (let c = 0; c < N_CLASSES; c++) {
    assert.ok(Math.abs(plan.sbOpen[c] - s.get(n.sbOpen)![c * 2 + 1]) < 1e-12);
    assert.ok(plan.sbCall3[c] + plan.sbJam[c] <= plan.sbOpen[c] + 1e-12);
    assert.ok(plan.bbCall[c] + plan.bb3bet[c] <= 1 + 1e-12);
    assert.ok(plan.bbCallJam[c] <= plan.bb3bet[c] + 1e-12);
  }
  const back = strategyFromPlan(tree, plan);
  for (const id of [n.sbOpen, n.bbVsOpen, n.sbVs3bet, n.bbVs4bet]) {
    const a = s.get(id)!;
    const b = back.get(id)!;
    for (let i = 0; i < a.length; i++) assert.ok(Math.abs(a[i] - b[i]) < 1e-12, `node ${id} entry ${i}`);
  }
});

test("each subgame is re-solved with the ranges that actually reach it", () => {
  const { tree, s } = lumpyStrategy();
  const plan = planFromStrategy(tree, s);
  const r = subgameRanges(plan);
  // Single-raised pot: SB's opens against BB's flats.
  assert.deepEqual(Array.from(r.srp.oop), Array.from(plan.sbOpen));
  assert.deepEqual(Array.from(r.srp.ip), Array.from(plan.bbCall));
  // 3-bet pot: SB's open-then-call against BB's 3-bets.
  assert.deepEqual(Array.from(r.threebet.oop), Array.from(plan.sbCall3));
  assert.deepEqual(Array.from(r.threebet.ip), Array.from(plan.bb3bet));
});

test("range files carry the floor, the right spot, pot and stack", () => {
  const { tree, s } = lumpyStrategy();
  const plan = planFromStrategy(tree, s);
  plan.sbOpen[CLASSES.indexOf("72o")] = 0; // folded outright
  const files = rangeFilesFor(plan);
  assert.deepEqual(files.map((f) => f.spot), [SUBGAMES.srp.spot, SUBGAMES.threebet.spot]);
  assert.equal(files[0].pot, 50);
  assert.equal(files[0].stack, 975);
  assert.equal(files[1].pot, 150);
  assert.equal(files[1].stack, 925);
  const srpOop = parseRangeString(files[0].oop);
  assert.equal(srpOop.size, 169);
  assert.deepEqual([...srpOop.keys()], gridHands(), "written in the solver's grid order");
  // The exploration floor keeps every hand in the solve, so every hand keeps an EV.
  assert.equal(srpOop.get("72o"), 0.02);
  for (const f of files) for (const str of [f.oop, f.ip]) {
    for (const v of parseRangeString(str).values()) assert.ok(v >= 0.02 && v <= 1);
  }
  const aks = CLASSES.indexOf("AKs");
  assert.ok(Math.abs(srpOop.get("AKs")! - Math.max(0.02, plan.sbOpen[aks])) < 5e-4);
});

test("damping averages realization plans, so the result is still a plan", () => {
  const { tree, s } = lumpyStrategy();
  const a = planFromStrategy(tree, s);
  const b: Plan = Object.fromEntries(
    Object.entries(a).map(([k, v]) => [k, Float64Array.from(v as Float64Array, (x) => x / 2)]),
  ) as unknown as Plan;
  assert.deepEqual(Array.from(dampPlan(a, b, 1).sbOpen), Array.from(b.sbOpen), "k=1 takes the new plan");
  const d = dampPlan(a, b, 2);
  for (let c = 0; c < N_CLASSES; c++) {
    assert.ok(Math.abs(d.sbOpen[c] - 0.75 * a.sbOpen[c]) < 1e-12);
    assert.ok(d.sbCall3[c] + d.sbJam[c] <= d.sbOpen[c] + 1e-12);
  }
  // k=3: prev carries two parts, the new response one.
  const t = dampPlan(a, b, 3);
  assert.ok(Math.abs(t.bbCall[5] - (2 * a.bbCall[5] + b.bbCall[5]) / 3) < 1e-12);
});

test("responses are averaged with linear weights and without pass 1", () => {
  const { tree, s } = lumpyStrategy();
  const a = planFromStrategy(tree, s);
  const scaled = (x: number) => {
    const p = dampPlan(a, a, 1);
    for (const key of PLAN_KEYS) p[key] = a[key].map((v) => v * x);
    return p;
  };
  const [r1, r2, r3, r4] = [1, 0.8, 0.4, 0.2].map(scaled);
  const at = (p: typeof a) => p.sbOpen[5] / a.sbOpen[5];
  const near = (x: number, y: number) => assert.ok(Math.abs(x - y) < 1e-12, `${x} vs ${y}`);
  assert.ok(a.sbOpen[5] > 0);
  near(at(averageResponses([r1])), 1); // pass 2 has nothing else to solve with
  near(at(averageResponses([r1, r2])), 0.8); // pass 1 is dropped
  near(at(averageResponses([r1, r2, r3])), (0.8 + 2 * 0.4) / 3);
  const four = averageResponses([r1, r2, r3, r4]);
  near(at(four), (0.8 + 2 * 0.4 + 3 * 0.2) / 6);
  for (let c = 0; c < N_CLASSES; c++) {
    assert.ok(four.sbCall3[c] + four.sbJam[c] <= four.sbOpen[c] + 1e-12, "still a plan");
    assert.ok(four.bbCall[c] + four.bb3bet[c] <= 1 + 1e-12, "still a plan");
  }
  assert.throws(() => averageResponses([]), /no responses/);
});

test("plan change is the combo-weighted share of hands that moved", () => {
  const { tree, s } = lumpyStrategy();
  const a = planFromStrategy(tree, s);
  assert.equal(planChange(a, a).max, 0);
  const b = dampPlan(a, a, 1);
  b.sbOpen = Float64Array.from(a.sbOpen);
  const aa = CLASSES.indexOf("AA");
  b.sbOpen[aa] = a.sbOpen[aa] + 0.5;
  const ch = planChange(a, b);
  assert.ok(Math.abs(ch.bySequence.sbOpen - 100 * 0.5 * PRIOR[aa]) < 1e-9);
  assert.equal(ch.max, ch.bySequence.sbOpen);
});

test("the stopping rule needs both subgames stable AND the plan near-unexploitable", () => {
  assert.equal(CONVERGENCE.stabilityRatio, 0.1);
  assert.equal(CONVERGENCE.nashConvBb, 0.05);
  const ok = { srp: 0.05, threebet: 0.08 };
  assert.equal(isConverged({ stability: ok, nashConvBb: 0.01 }), true);
  assert.equal(isConverged({ stability: { srp: 0.05, threebet: 0.1 } , nashConvBb: 0.01 }), false);
  assert.equal(isConverged({ stability: ok, nashConvBb: 0.05 }), false);
  assert.equal(isConverged({ stability: null, nashConvBb: 0.0 }), false, "pass 1 has nothing to compare");
});

test("classEv refuses a table that cannot price every hand, or the wrong pot", () => {
  const fake = (coverage: number, pot: number) =>
    ({
      pot,
      stack: 975,
      coverage: () => coverage,
      classMean: () => new Map(CLASSES.map((c) => [c, 25])),
    }) as unknown as EvTable;
  assert.throws(() => classEv(fake(1300, 50), SUBGAMES.srp), /coverage/);
  assert.throws(() => classEv(fake(1326, 55), SUBGAMES.srp), /pot/);
  const ev = classEv(fake(1326, 50), SUBGAMES.srp);
  assert.equal(ev.oop.length, N_CLASSES);
  assert.equal(ev.oop[0], 25);
});

test("solving the blind battle on synthetic EVs converges and is deterministic", () => {
  const evs = syntheticEvs();
  const a = solveBvb(evs, EQUITY, { iterations: 2000 });
  const b = solveBvb(evs, EQUITY, { iterations: 2000 });
  assert.ok(a.nashConv.total / 10 < CONVERGENCE.nashConvBb, `NashConv ${a.nashConv.total / 10}bb`);
  assert.deepEqual(Array.from(a.plan.sbOpen), Array.from(b.plan.sbOpen));
  // The strongest hand never folds preflop.
  const aa = CLASSES.indexOf("AA");
  assert.ok(a.plan.sbOpen[aa] > 0.99);
});

const SRP_DIR = `${REPO}solver/ev-strat/${SUBGAMES.srp.spot}`;
const TB_DIR = `${REPO}solver/ev-strat/${SUBGAMES.threebet.spot}`;
test(
  "pass 1 on the real ev-strat EVs: AA opens, the solve converges",
  { skip: !existsSync(SRP_DIR) || !existsSync(TB_DIR) ? "ev-strat is local-only" : false },
  () => {
    const w = loadFlopWeights(`${REPO}solver/flops/set-25.json`);
    const evs: BvbEvs = {
      srp: classEv(loadEvTable(SRP_DIR, w), SUBGAMES.srp),
      threebet: classEv(loadEvTable(TB_DIR, w), SUBGAMES.threebet),
    };
    const r = solveBvb(evs, EQUITY, { iterations: 2000 });
    assert.ok(r.nashConv.total / 10 < CONVERGENCE.nashConvBb, `NashConv ${r.nashConv.total / 10}bb`);
    assert.ok(r.plan.sbOpen[CLASSES.indexOf("AA")] > 0.99);
    assert.equal(BVB_HISTORY, "UTG:f,HJ:f,CO:f,BTN:f");
  },
);
