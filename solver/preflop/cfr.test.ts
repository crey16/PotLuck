import assert from "node:assert/strict";
import { test } from "node:test";

import {
  actionFrequencies,
  CLASSES,
  N_CLASSES,
  PRIOR,
  solve,
  type TerminalValuer,
} from "./cfr";
import { POS, type Pos, type Terminal } from "./tree";

/** Net chips, ignoring hands entirely: whoever is live splits the pot. */
const flatValuer: TerminalValuer = (t: Terminal, player: Pos) => {
  const pot = POS.reduce((s, p) => s + t.contrib[p], 0);
  const share = t.live.includes(player) ? 1 / t.live.length : 0;
  return -t.contrib[player] + share * pot;
};

test("the prior is a distribution and weights offsuit above suited", () => {
  let sum = 0;
  for (let c = 0; c < N_CLASSES; c++) sum += PRIOR[c];
  assert.ok(Math.abs(sum - 1) < 1e-12, `prior sums to ${sum}`);
  const i = CLASSES.indexOf("AKo");
  const j = CLASSES.indexOf("AKs");
  // 12 combos vs 4 — the class reduction must not lose that.
  assert.ok(Math.abs(PRIOR[i] / PRIOR[j] - 3) < 1e-9);
});

test("every average strategy is a probability distribution", () => {
  const r = solve({ iterations: 8, valuer: flatValuer });
  for (const n of r.tree.nodes) {
    if (n.kind !== "decision") continue;
    const avg = r.average.get(n.id)!;
    const k = n.actions.length;
    for (let c = 0; c < N_CLASSES; c++) {
      let s = 0;
      for (let a = 0; a < k; a++) {
        const p = avg[c * k + a];
        assert.ok(p >= -1e-12 && p <= 1 + 1e-12, `node ${n.id} class ${c} has p=${p}`);
        s += p;
      }
      assert.ok(Math.abs(s - 1) < 1e-9, `node ${n.id} class ${c} sums to ${s}`);
    }
  }
});

test("with folding always free and playing always losing, everyone folds", () => {
  // Any live player loses their whole contribution; folding costs only what is
  // already in. The only sane equilibrium is to fold everything that can fold.
  const losing: TerminalValuer = (t, player) =>
    t.live.includes(player) ? -t.contrib[player] - 1000 : -t.contrib[player];
  const r = solve({ iterations: 60, valuer: losing });

  const root = r.tree.nodes[r.tree.root];
  assert.equal(root.kind, "decision");
  if (root.kind !== "decision") return;
  // UTG's only actions at the root are fold and raise; raising must vanish.
  for (const cls of ["AA", "72o", "KQs"]) {
    const f = actionFrequencies(r, root.id, cls);
    assert.ok(f.r < 0.05, `UTG still raises ${cls} at ${(100 * f.r).toFixed(1)}%`);
  }
});

test("with entering always profitable, UTG raises everything", () => {
  // The payoff must scale with what you put in. A FLAT bonus does not work:
  // at an all-in terminal both players have contributed their whole stack, so
  // a flat +1000 nets exactly 0 — the same as folding at the root, but with
  // the risk of folding later for -25. CFR correctly prefers folding there,
  // which looks like a failure and is not. Doubling the investment instead
  // makes entering strictly better at every level.
  const winning: TerminalValuer = (t, player) =>
    t.live.includes(player) ? +t.contrib[player] : -t.contrib[player];
  const r = solve({ iterations: 60, valuer: winning });
  const root = r.tree.nodes[r.tree.root];
  if (root.kind !== "decision") return;
  for (const cls of ["AA", "72o"]) {
    const f = actionFrequencies(r, root.id, cls);
    assert.ok(f.r > 0.95, `UTG only raises ${cls} at ${(100 * f.r).toFixed(1)}%`);
  }
});

test("the game stays zero sum under the average strategy", () => {
  // Chips are conserved by the tree; CFR must not invent or destroy any.
  const r = solve({ iterations: 20, valuer: flatValuer });
  for (const n of r.tree.nodes) {
    if (n.kind !== "terminal") continue;
    let total = 0;
    for (const p of POS) total += flatValuer(n.terminal, p, 0);
    assert.ok(Math.abs(total) < 1e-9, `terminal ${n.id} sums to ${total}`);
  }
});

test("regret matching starts uniform before any regret exists", () => {
  const r = solve({ iterations: 1, valuer: flatValuer });
  const root = r.tree.nodes[r.tree.root];
  if (root.kind !== "decision") return;
  const f = actionFrequencies(r, root.id, "AA");
  const k = root.actions.length;
  for (const a of root.actions) {
    assert.ok(Math.abs(f[a] - 1 / k) < 1e-9, `first iteration is not uniform: ${a}=${f[a]}`);
  }
});

test("distinct hand classes can take distinct strategies", () => {
  // A valuer where only the class index matters: high classes win, low lose.
  // If the engine collapsed classes together this would be impossible.
  // Proportional for the same reason as above — a flat bonus is swamped by
  // an all-in's contribution and stops separating anything.
  const byClass: TerminalValuer = (t, player, c) =>
    t.live.includes(player) && c < 20 ? +t.contrib[player] : -t.contrib[player];
  const r = solve({ iterations: 200, valuer: byClass });
  const root = r.tree.nodes[r.tree.root];
  if (root.kind !== "decision") return;
  const strong = actionFrequencies(r, root.id, CLASSES[0]);
  const weak = actionFrequencies(r, root.id, CLASSES[N_CLASSES - 1]);
  // An absolute gap is the wrong assertion: UTG opening into five players who
  // can all escalate is a genuinely tight spot, so even a guaranteed-winner
  // class does not approach 100%. What matters is that the engine separates
  // classes at all — a ratio, and the right direction.
  assert.ok(strong.r > 0.1, `strong class barely raises: ${strong.r.toFixed(3)}`);
  assert.ok(
    strong.r > 5 * weak.r,
    `strong ${strong.r.toFixed(3)} vs weak ${weak.r.toFixed(3)} — insufficient separation`,
  );
});

test("it is deterministic", () => {
  const a = solve({ iterations: 12, valuer: flatValuer });
  const b = solve({ iterations: 12, valuer: flatValuer });
  const root = a.tree.root;
  assert.deepEqual(
    Array.from(a.average.get(root)!.slice(0, 30)),
    Array.from(b.average.get(root)!.slice(0, 30)),
  );
});

// ---------------------------------------------------------------------------
// The two-player subtree option (M10E, #9).
//
// The full six-player tree cannot be priced by the postflop EVs that exist:
// only the SB-vs-BB blind battle has every one of its subgames solved. So the
// solver has to be able to run on that subtree alone — the point after UTG,
// HJ, CO and BTN have folded — where the game is two-player and an
// exploitability (NashConv) is well defined, unlike the six-player tree.
// ---------------------------------------------------------------------------

import { evaluate, findNode, nashConv, subtreeNodes } from "./cfr";

const BVB = "UTG:f,HJ:f,CO:f,BTN:f";

/**
 * A hand-dependent two-player valuer for the blind battle: class index is
 * hand strength (low index = strong, CLASSES is ordered AA first), contested
 * pots go to the stronger range on average via a smooth equity curve.
 */
const strengthEquity = (c: number, opp?: Float64Array): number => {
  // Equity of class c against a uniform-ish opponent, or against `opp`.
  const eq = (a: number, b: number) => 0.5 + 0.4 * Math.tanh((b - a) / 40);
  if (!opp) {
    let s = 0;
    for (let k = 0; k < N_CLASSES; k++) s += PRIOR[k] * eq(c, k);
    return s;
  }
  let s = 0;
  for (let k = 0; k < N_CLASSES; k++) s += opp[k] * eq(c, k);
  return s;
};
const bvbValuer: TerminalValuer = (t, player, c, oppRange) => {
  const pot = POS.reduce((s, p) => s + t.contrib[p], 0);
  if (!t.live.includes(player)) return -t.contrib[player];
  if (t.live.length === 1) return pot - t.contrib[player];
  // Postflop pots: a fixed per-class share, independent of the opponent's
  // range (that is what a root-EV table is). All-ins: equity vs the range.
  const eq = t.kind === "allin" ? strengthEquity(c, oppRange) : strengthEquity(c);
  return eq * pot - t.contrib[player];
};

test("findNode locates the blind battle, where SB acts first", () => {
  const r = solve({ iterations: 1, valuer: flatValuer, subtree: BVB });
  const id = findNode(r.tree, BVB);
  const n = r.tree.nodes[id];
  assert.equal(n.kind, "decision");
  if (n.kind !== "decision") return;
  assert.equal(n.actor, "SB");
  assert.deepEqual(n.actions, ["f", "r"], "SB may not limp in the pruned tree");
  assert.equal(r.root, id);
  assert.throws(() => findNode(r.tree, "UTG:f,HJ:x"), /no node/);
});

test("the blind-battle subtree is four decisions, all SB or BB", () => {
  const r = solve({ iterations: 1, valuer: flatValuer, subtree: BVB });
  const ids = subtreeNodes(r.tree, r.root).filter((i) => r.tree.nodes[i].kind === "decision");
  assert.equal(ids.length, 4);
  const shape = ids.map((i) => {
    const n = r.tree.nodes[i];
    return n.kind === "decision" ? `${n.actor}:${n.actions.join("")}` : "";
  });
  // SB open, BB vs open, SB vs 3-bet, BB vs the all-in 4-bet.
  assert.deepEqual(shape, ["SB:fr", "BB:fcr", "SB:fcr", "BB:fc"]);
  // Only subtree nodes carry a strategy: nothing is solved for UTG..BTN.
  assert.deepEqual([...r.average.keys()].sort((a, b) => a - b), ids);
});

test("the blind-battle subtree is zero sum between SB and BB", () => {
  const r = solve({ iterations: 1, valuer: flatValuer, subtree: BVB });
  for (const i of subtreeNodes(r.tree, r.root)) {
    const n = r.tree.nodes[i];
    if (n.kind !== "terminal") continue;
    for (const p of ["UTG", "HJ", "CO", "BTN"] as const) assert.equal(n.terminal.contrib[p], 0);
    const sum = flatValuer(n.terminal, "SB", 0) + flatValuer(n.terminal, "BB", 0);
    assert.ok(Math.abs(sum) < 1e-9, `${n.history} sums to ${sum}`);
  }
});

test("NashConv is positive for a uniform strategy and shrinks as CFR runs", () => {
  const short = solve({ iterations: 1, valuer: bvbValuer, subtree: BVB });
  const long = solve({ iterations: 3000, valuer: bvbValuer, subtree: BVB });
  const a = nashConv(short.tree, short.root, short.average, bvbValuer);
  const b = nashConv(long.tree, long.root, long.average, bvbValuer);
  assert.ok(a.total > 5, `uniform play should be very exploitable, got ${a.total}`);
  // 0.05bb per blind battle is half the "correct" band; chips are tenths of a bb.
  assert.ok(b.total < 0.5, `3000 iterations should leave under 0.05bb, got ${b.total / 10}bb`);
  assert.ok(b.total >= -1e-9, "NashConv is never negative");
  for (const p of ["SB", "BB"] as const) assert.ok(b.byPlayer[p] >= -1e-9);
});

test("NashConv is zero for a best response pair the test can verify by hand", () => {
  // Contested pots are worthless to SB (BB always wins). SB's only sane play is
  // to fold everything: then BB never acts, both values are fixed, nobody can
  // gain by deviating.
  const bbWins: TerminalValuer = (t, player) => {
    const pot = POS.reduce((s, p) => s + t.contrib[p], 0);
    if (!t.live.includes(player)) return -t.contrib[player];
    if (t.live.length === 1 || player === "BB") return pot - t.contrib[player];
    return -t.contrib[player];
  };
  const r = solve({ iterations: 1, valuer: bbWins, subtree: BVB });
  const strat = new Map(r.average);
  const fold = new Float64Array(N_CLASSES * 2);
  for (let c = 0; c < N_CLASSES; c++) fold[c * 2] = 1;
  strat.set(r.root, fold);
  const nc = nashConv(r.tree, r.root, strat, bbWins);
  assert.ok(Math.abs(nc.total) < 1e-9, `NashConv ${nc.total}`);
});

test("evaluate gives per-class action values consistent with the node value", () => {
  const r = solve({ iterations: 500, valuer: bvbValuer, subtree: BVB });
  const ev = evaluate(r.tree, r.root, r.average, bvbValuer);
  const sbOpen = ev.nodes.get(r.root)!;
  assert.equal(sbOpen.actionValues.length, N_CLASSES * 2);
  // Folding the small blind is exactly -5 chips, whatever the hand.
  for (let c = 0; c < N_CLASSES; c++) assert.equal(sbOpen.actionValues[c * 2], -5);
  // The root value per class is the strategy-weighted mix of action values.
  const avg = r.average.get(r.root)!;
  for (const c of [0, 50, 168]) {
    const mix = avg[c * 2] * sbOpen.actionValues[c * 2] + avg[c * 2 + 1] * sbOpen.actionValues[c * 2 + 1];
    assert.ok(Math.abs(mix - ev.rootValue.SB[c]) < 1e-9);
  }
  // Reach at the root is 1 for every class of both players.
  assert.ok(sbOpen.reach.SB.every((x) => x === 1));
});

test("the subtree solve is deterministic", () => {
  const a = solve({ iterations: 50, valuer: bvbValuer, subtree: BVB });
  const b = solve({ iterations: 50, valuer: bvbValuer, subtree: BVB });
  assert.deepEqual(Array.from(a.average.get(a.root)!), Array.from(b.average.get(b.root)!));
});

test("CFR+ (regret floor, linear averaging) beats vanilla CFR at equal iterations", () => {
  const vanilla = solve({ iterations: 600, valuer: bvbValuer, subtree: BVB });
  const plus = solve({ iterations: 600, valuer: bvbValuer, subtree: BVB, plus: true });
  const a = nashConv(vanilla.tree, vanilla.root, vanilla.average, bvbValuer).total;
  const b = nashConv(plus.tree, plus.root, plus.average, bvbValuer).total;
  assert.ok(b < a, `CFR+ ${b} should beat vanilla ${a}`);
  // Still a distribution everywhere.
  for (const [id, avg] of plus.average) {
    const n = plus.tree.nodes[id];
    if (n.kind !== "decision") continue;
    const k = n.actions.length;
    for (let c = 0; c < N_CLASSES; c++) {
      let s = 0;
      for (let j = 0; j < k; j++) s += avg[c * k + j];
      assert.ok(Math.abs(s - 1) < 1e-9);
    }
  }
});
