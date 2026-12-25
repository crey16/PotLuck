// Tests for compare.mjs (issue #4). queue-equivalence.sh and equivalence.sh
// both trust its exit code, so a comparator that passes a malformed candidate
// would make every equivalence check meaningless.
//
//   node --test solver/benches/compare.test.mjs
//
// Plain node:test, no dependencies. CI runs it in the solver job.

import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const COMPARE = join(dirname(fileURLToPath(import.meta.url)), "compare.mjs");
const dir = mkdtempSync(join(tmpdir(), "compare-test-"));
let n = 0;

function write(doc, gz = false) {
  const p = join(dir, `f${n++}.json${gz ? ".gz" : ""}`);
  const raw = Buffer.from(typeof doc === "string" ? doc : JSON.stringify(doc));
  writeFileSync(p, gz ? gzipSync(raw) : raw);
  return p;
}

function run(mode, base, cand) {
  const gz = mode === "instances";
  const r = spawnSync(process.execPath, [COMPARE, mode, write(base, gz), write(cand, gz)], { encoding: "utf8" });
  return { code: r.status, out: r.stdout + r.stderr };
}

const ev = (over = {}) => ({
  flop: "Qc9c4d",
  pot: 150,
  stack: 925,
  exploitability: 0.434,
  players: [
    { hands: ["AhKh", "2d2c"], ev: [12.5, -3.25], weight: [0.5, 0.5] },
    { hands: ["QsJs"], ev: [1.0], weight: [1.0] },
  ],
  ...over,
});

const inst = (f = [10, 20, 30], extra = {}) => ({
  instances: [
    {
      hero: 0,
      hand: "AhKh",
      bot: "2d2c",
      ends: [],
      nodes: { "": { pre: [], a: ["x", "b"], tb: 0, st: 0, f, l: [0, 1, 2], eq: 128, ...extra } },
    },
  ],
});

// --- ev mode -----------------------------------------------------------------

test("ev: identical files pass bitwise", () => {
  const r = run("ev", ev(), ev());
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /BITWISE IDENTICAL/);
});

for (const [label, value] of [
  ["null", null],
  ["a string", "0.434"],
  ["missing", undefined],
]) {
  test(`ev: candidate exploitability ${label} fails, never reads as 0`, () => {
    const cand = ev();
    if (value === undefined) delete cand.exploitability;
    else cand.exploitability = value;
    const base = ev({ exploitability: 0 }); // the old bug: null - 0 == 0 passed
    const r = run("ev", base, cand);
    assert.equal(r.code, 1, r.out);
    assert.match(r.out, /exploitability/);
  });
}

test("ev: baseline exploitability null fails too", () => {
  const r = run("ev", ev({ exploitability: null }), ev({ exploitability: 0 }));
  assert.equal(r.code, 1, r.out);
});

test("ev: a non-numeric EV fails", () => {
  const cand = ev();
  cand.players[0].ev[1] = null;
  const base = ev();
  base.players[0].ev[1] = 0; // null - 0 would otherwise be |d| = 0
  const r = run("ev", base, cand);
  assert.equal(r.code, 1, r.out);
});

test("ev: different array lengths inside a player fail", () => {
  const cand = ev();
  cand.players[0].ev.push(7);
  const r = run("ev", ev(), cand);
  assert.equal(r.code, 1, r.out);
});

// --- instances mode -------------------------------------------------------------

test("instances: identical files pass bitwise", () => {
  const r = run("instances", inst(), inst());
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /BITWISE IDENTICAL/);
});

test("instances: a one-step u8 drift is within tolerance", () => {
  const r = run("instances", inst([10, 20, 30]), inst([11, 20, 29]));
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /within tolerance/);
});

test("instances: a SHORTER candidate f[] fails (was NaN > tol == false)", () => {
  const r = run("instances", inst([10, 20, 30]), inst([10, 20]));
  assert.equal(r.code, 1, r.out);
  assert.match(r.out, /length/);
});

test("instances: a LONGER candidate f[] fails", () => {
  const r = run("instances", inst([10, 20, 30]), inst([10, 20, 30, 40]));
  assert.equal(r.code, 1, r.out);
  assert.match(r.out, /length/);
});

test("instances: a non-finite value in f[] fails", () => {
  const r = run("instances", inst([10, 20, 30]), inst([10, null, 30]));
  assert.equal(r.code, 1, r.out);
});

test("instances: a non-numeric eq fails", () => {
  const r = run("instances", inst(), inst(undefined, { eq: "128" }));
  assert.equal(r.code, 1, r.out);
});
