/**
 * The blind-battle pack candidate (M10E, #9): assembly and validation.
 *
 * The validator is the publication gate's second half (the first is the
 * composition gate in accuracy.ts). Each mutation test below breaks exactly
 * one property and requires the validator to name it — a validator that
 * passes everything is indistinguishable from one that works until it is
 * shown failing.
 */
import { strict as assert } from "node:assert";
import { test } from "node:test";

import { CLASSES, N_CLASSES } from "./cfr";
import { SUBGAMES, loadEquity, type BvbEvs } from "./bvb";
import { ROLE_KEYS, assemblePack, validateBvbPack, type BvbPack } from "./bvbPack";

const EQUITY = loadEquity();
const FLOPS = ["Ac4c2d", "Kd7h2s", "8c8d5h", "9c8d5h", "JcTc7d", "Qh6d2c"];
const STRATA = new Map(FLOPS.map((f, i) => [f, i < 3 ? "a" : "b"]));
const WEIGHTS = FLOPS.map(() => 1 / FLOPS.length);

function evsWithNoise(seed: number): BvbEvs {
  const share = (c: number, pot: number) =>
    pot * (0.5 + 0.35 * Math.tanh((84 - c) / 50)) + Math.sin(c * 7 + seed) * 0.02 * pot;
  const mk = (pot: number) => ({
    oop: Float64Array.from({ length: N_CLASSES }, (_, c) => share(c, pot) * 0.95),
    ip: Float64Array.from({ length: N_CLASSES }, (_, c) => share(c, pot)),
  });
  return { srp: mk(SUBGAMES.srp.pot), threebet: mk(SUBGAMES.threebet.pot) };
}

let cached: BvbPack | undefined;
function pack(): BvbPack {
  if (cached) return cached;
  const perFlop = FLOPS.map((_, i) => evsWithNoise(i + 1));
  cached = assemblePack({
    evs: evsWithNoise(0),
    perFlop,
    flops: FLOPS,
    flopWeights: WEIGHTS,
    strata: STRATA,
    equity: EQUITY,
    iterations: 3000,
    provenance: { pass: 3 },
  });
  return cached;
}
const clone = (): BvbPack => JSON.parse(JSON.stringify(pack()));

test("the assembled pack is valid", () => {
  assert.deepEqual(validateBvbPack(pack()), []);
});

test("four roles, every class, integer frequencies summing to 10000", () => {
  const p = pack();
  assert.deepEqual(Object.keys(p.roles), [...ROLE_KEYS]);
  assert.equal(p.status, "candidate");
  for (const key of ROLE_KEYS) {
    const role = p.roles[key];
    assert.deepEqual(Object.keys(role.hands).sort(), [...CLASSES].sort());
    for (const h of Object.values(role.hands)) {
      assert.equal(h.freq.reduce((a, b) => a + b, 0), 10000);
      assert.ok(h.freq.every(Number.isInteger));
      assert.ok(h.ev.every(Number.isInteger));
    }
  }
});

test("folding costs exactly what was posted or bet, in mbb", () => {
  const p = pack();
  const foldEv = (key: (typeof ROLE_KEYS)[number]) => {
    const role = p.roles[key];
    const i = role.actions.findIndex((a) => a.code === "f");
    return new Set(Object.values(role.hands).map((h) => h.ev[i]));
  };
  assert.deepEqual([...foldEv("sb_unopened")], [-500]);
  assert.deepEqual([...foldEv("bb_vs_open")], [-1000]);
  assert.deepEqual([...foldEv("sb_vs_3bet")], [-2500]);
  assert.deepEqual([...foldEv("bb_vs_jam")], [-7500]);
});

test("a fold is exact, so its standard error is zero; contested actions carry one", () => {
  const p = pack();
  const role = p.roles.bb_vs_open;
  const f = role.actions.findIndex((a) => a.code === "f");
  const c = role.actions.findIndex((a) => a.code === "c");
  assert.ok(Object.values(role.hands).every((h) => h.se[f] === 0));
  assert.ok(Object.values(role.hands).some((h) => h.se[c] > 0));
});

test("the validator catches a frequency vector that does not sum to 10000", () => {
  const p = clone();
  p.roles.sb_unopened.hands.AA.freq[0] += 1;
  assert.match(validateBvbPack(p).join("\n"), /AA.*sum/);
});

test("the validator catches a missing or illegal class", () => {
  const p = clone();
  delete (p.roles.bb_vs_jam.hands as Record<string, unknown>)["72o"];
  (p.roles.bb_vs_jam.hands as Record<string, unknown>)["72x"] = p.roles.bb_vs_jam.hands.AA;
  const errs = validateBvbPack(p).join("\n");
  assert.match(errs, /72o/);
  assert.match(errs, /72x/);
});

test("the validator catches a fold EV that is not the posted amount", () => {
  const p = clone();
  const i = p.roles.sb_vs_3bet.actions.findIndex((a) => a.code === "f");
  p.roles.sb_vs_3bet.hands.KK.ev[i] = -2400;
  assert.match(validateBvbPack(p).join("\n"), /fold/);
});

test("the validator catches an incoherent strategy: a heavily played losing action", () => {
  const p = clone();
  const h = p.roles.sb_unopened.hands.AA;
  // Make AA fold 90% while folding is worth -0.5bb and opening far more.
  const f = p.roles.sb_unopened.actions.findIndex((a) => a.code === "f");
  h.freq = h.freq.map((_, i) => (i === f ? 9000 : 1000));
  assert.match(validateBvbPack(p).join("\n"), /incoherent/);
});

test("the validator catches an illegal flop in the provenance", () => {
  const p = clone();
  p.provenance.subgames.srp.flops[0] = "AcAc2d";
  assert.match(validateBvbPack(p).join("\n"), /flop/);
});

test("the validator catches negative or non-integer standard errors", () => {
  const p = clone();
  p.roles.bb_vs_open.hands.QQ.se[1] = -3;
  assert.match(validateBvbPack(p).join("\n"), /se/);
});
