#!/usr/bin/env node
// Equivalence comparator for issue #4. Plain Node (no deps, no tsx).
//
//   node compare.mjs ev        <baseline.ev.json>        <candidate.ev.json>
//   node compare.mjs instances <baseline.json.gz>        <candidate.json.gz>
//
// Exit 0 = equivalent (bitwise or within tolerance), 1 = not equivalent.
//
// TOLERANCES — and why they are these numbers:
//
//   EV_TOL_CHIPS = 0.05 chips = 0.005bb per hand (10 chips = 1bb).
//     The exported play pack quantises EV loss in 0.5-chip (0.05bb) steps
//     (EV_STEP_BB in lib/play/verdict.ts), so a drift ten times smaller than
//     one quantisation step cannot change any number a player sees. It is
//     also ~80x below the ~0.4bb jackknife SE docs/16 measures across flops.
//     A parallel version that changes float summation order is expected to
//     drift by ~1e-4 chips; 0.05 is a ceiling, not a target.
//   WEIGHT_TOL = 1e-6. Normalised range weights do not depend on the solve at
//     all — they must match to float precision or the INPUT changed.
//   EXPL_TOL_CHIPS = 0.05 chips. Exploitability at the stopping iteration.
//   ITER drift: not checked directly (root-ev does not print it), but if a
//     reordered sum moves the convergence check across a 10-iteration
//     boundary, EVs shift by far more than EV_TOL and this check fails.
//     That is the intended behaviour: it means "not equivalent on this input".
//
//   Instances (main.rs export): u8 frequencies / EV losses may differ by at
//     most U8_TOL = 1 step, and the tree of sampled bot actions and cards must
//     be IDENTICAL. Sampling is RNG-driven off the solved strategy, so if a
//     probability moves enough to change one sample the whole downstream
//     script diverges — that is reported as a structural mismatch (FAIL).

import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";

const EV_TOL_CHIPS = 0.05;
const WEIGHT_TOL = 1e-6;
const EXPL_TOL_CHIPS = 0.05;
const U8_TOL = 1;

const [mode, basePath, candPath] = process.argv.slice(2);
if (!mode || !basePath || !candPath) {
  console.error("usage: compare.mjs ev|instances <baseline> <candidate>");
  process.exit(2);
}

const readRaw = (p) => (p.endsWith(".gz") ? gunzipSync(readFileSync(p)) : readFileSync(p));
const baseRaw = readRaw(basePath);
const candRaw = readRaw(candPath);
const base = JSON.parse(baseRaw.toString("utf8"));
const cand = JSON.parse(candRaw.toString("utf8"));
const bitwise = Buffer.compare(baseRaw, candRaw) === 0;

const fail = (msg) => {
  console.log(`FAIL [${mode}] ${msg}`);
  process.exit(1);
};

// Every number compared below must be a real, finite JSON number. Without
// this, null coerces to 0 in arithmetic (null - 0 == 0 "passes") and a
// missing element gives NaN, and every `NaN > tol` comparison is false.
const isNum = (x) => typeof x === "number" && Number.isFinite(x);
const num = (x, what) => {
  if (!isNum(x)) fail(`${what}: ${JSON.stringify(x)} is not a finite number`);
  return x;
};
const sameLength = (b, c, what) => {
  if (!Array.isArray(b) || !Array.isArray(c)) fail(`${what}: not an array`);
  if (b.length !== c.length) fail(`${what}: length ${b.length} vs ${c.length}`);
};

if (mode === "ev") {
  for (const k of ["flop", "pot", "stack"]) {
    if (base[k] !== cand[k]) fail(`${k}: baseline ${base[k]} vs candidate ${cand[k]}`);
  }
  const dExpl = Math.abs(
    num(base.exploitability, "baseline exploitability") - num(cand.exploitability, "candidate exploitability"),
  );
  if (dExpl > EXPL_TOL_CHIPS) {
    fail(`exploitability ${base.exploitability} vs ${cand.exploitability} (|d|=${dExpl} > ${EXPL_TOL_CHIPS})`);
  }
  let maxEv = 0;
  let maxEvAt = "";
  let maxW = 0;
  for (let p = 0; p < 2; p++) {
    const b = base.players[p];
    const c = cand.players[p];
    if (b.hands.length !== c.hands.length) fail(`player ${p}: ${b.hands.length} vs ${c.hands.length} hands`);
    for (const k of ["hands", "ev", "weight"]) {
      sameLength(b.hands, b[k], `baseline player ${p} ${k}`);
      sameLength(c.hands, c[k], `candidate player ${p} ${k}`);
    }
    for (let i = 0; i < b.hands.length; i++) {
      if (b.hands[i] !== c.hands[i]) fail(`player ${p} hand ${i}: ${b.hands[i]} vs ${c.hands[i]} (order changed)`);
      const dEv = Math.abs(num(b.ev[i], `baseline p${p} ev[${i}]`) - num(c.ev[i], `candidate p${p} ev[${i}]`));
      if (!(dEv <= EV_TOL_CHIPS)) fail(`player ${p} ${b.hands[i]}: ev ${b.ev[i]} vs ${c.ev[i]} (|d|=${dEv} > ${EV_TOL_CHIPS})`);
      if (dEv > maxEv) [maxEv, maxEvAt] = [dEv, `p${p} ${b.hands[i]}`];
      const dW = Math.abs(
        num(b.weight[i], `baseline p${p} weight[${i}]`) - num(c.weight[i], `candidate p${p} weight[${i}]`),
      );
      if (!(dW <= WEIGHT_TOL)) fail(`player ${p} ${b.hands[i]}: weight ${b.weight[i]} vs ${c.weight[i]}`);
      maxW = Math.max(maxW, dW);
    }
  }
  console.log(
    bitwise
      ? `PASS [ev] BITWISE IDENTICAL (${base.players[0].hands.length}+${base.players[1].hands.length} hands)`
      : `PASS [ev] within tolerance: max |dEV| ${maxEv.toExponential(3)} chips at ${maxEvAt} (tol ${EV_TOL_CHIPS}), ` +
          `max |dW| ${maxW.toExponential(3)}, |dExpl| ${dExpl.toExponential(3)}`,
  );
  process.exit(0);
}

if (mode === "instances") {
  if (base.instances.length !== cand.instances.length) {
    fail(`${base.instances.length} vs ${cand.instances.length} instances`);
  }
  let maxU8 = 0;
  base.instances.forEach((b, k) => {
    const c = cand.instances[k];
    const where = `instance ${k}`;
    if (b.hero !== c.hero || b.hand !== c.hand || b.bot !== c.bot) {
      fail(`${where}: deal ${b.hand}/${b.bot} vs ${c.hand}/${c.bot} — RNG stream diverged`);
    }
    const bk = Object.keys(b.nodes).join("|");
    const ck = Object.keys(c.nodes).join("|");
    if (bk !== ck) fail(`${where}: hero-node paths differ — sampled script diverged`);
    if (JSON.stringify(b.ends) !== JSON.stringify(c.ends)) fail(`${where}: terminal scripts differ`);
    for (const key of Object.keys(b.nodes)) {
      const bn = b.nodes[key];
      const cn = c.nodes[key];
      if (JSON.stringify([bn.pre, bn.a, bn.tb, bn.st]) !== JSON.stringify([cn.pre, cn.a, cn.tb, cn.st])) {
        fail(`${where} node "${key}": script/actions differ`);
      }
      for (const field of ["f", "l"]) {
        sameLength(bn[field], cn[field], `${where} node "${key}" ${field}`);
        bn[field].forEach((v, i) => {
          const d = Math.abs(num(v, `baseline ${where} ${field}[${i}]`) - num(cn[field][i], `candidate ${where} ${field}[${i}]`));
          if (d > U8_TOL) fail(`${where} node "${key}" ${field}[${i}]: ${v} vs ${cn[field][i]}`);
          maxU8 = Math.max(maxU8, d);
        });
      }
      const dEq = Math.abs(num(bn.eq, `baseline ${where} eq`) - num(cn.eq, `candidate ${where} eq`));
      if (dEq > U8_TOL) fail(`${where} node "${key}" eq: ${bn.eq} vs ${cn.eq}`);
      maxU8 = Math.max(maxU8, dEq);
    }
  });
  console.log(
    bitwise
      ? `PASS [instances] BITWISE IDENTICAL (${base.instances.length} instances)`
      : `PASS [instances] within tolerance: max u8 delta ${maxU8} (tol ${U8_TOL})`,
  );
  process.exit(0);
}

console.error(`unknown mode ${mode}`);
process.exit(2);
