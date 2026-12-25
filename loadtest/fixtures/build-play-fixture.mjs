#!/usr/bin/env node
// Build loadtest/fixtures/play-hands.json: scripted, server-valid decision
// paths through the /play solve pack, for scenarios/play.js.
//
// Why a fixture: the browser plays /play from the same pack (public/solves/)
// and knows each node's legal actions locally; the API only validates. A load
// test cannot ask the API "what is my next node" — it has to already know, or
// every decision is a 409 and the run measures error handling. So this
// script walks the pack the way api/play_solver.py::next_node_or_end does
// and writes the paths down.
//
// The walk (must stay in step with api/play_solver.py):
//   1. node_path "preflop", action from preflop.json's role for the hero
//      (BTN raises "r", BB calls "c" — the non-fold action, so the hand
//      continues the way a player who sees a flop plays it).
//   2. then "root" (path ""), and at each node an action drawn by the
//      solver's own frequencies (`f`, u8); the next path appends the
//      action's index ("0", "0.1", ...), until the path is in `ends`.
//
// The fixture records the catalog content_hash; play.js checks it against
// GET /api/play/pack and refuses to run on a mismatch (a re-solved pack
// changes the tree and the fixture would 409).
//
//   node loadtest/fixtures/build-play-fixture.mjs [--flops 6] [--hands-per-flop 20] [--seed 21] [--out path]
//
// Two committed fixtures, both checked fresh by play-fixture.test.mjs:
//   play-hands.json     --flops 6 (the default): the warm-cache control. Six
//                       flops stay hot even in the old lru_cache(maxsize=6).
//   play-hands-25.json  --flops 25 --out loadtest/fixtures/play-hands-25.json:
//                       every flop in the pack, the realistic "random hands"
//                       load. Before #45 most of its decisions re-parsed a
//                       ~400KB solve file (~3.5 ms of GIL-held json.loads);
//                       #45 sized the cache to hold the whole pack.
// Run with PLAY_FIXTURE=../fixtures/play-hands-25.json; run.sh records which
// fixture each run used.

import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");
const PACK = join(REPO, "solver", "pack", "srp-btn-bb");

function arg(name, fallback) {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 ? process.argv[index + 1] : fallback;
}

const FLOPS = Number(arg("flops", 6));
const PER_FLOP = Number(arg("hands-per-flop", 20));
const SEED = Number(arg("seed", 21));
const OUT = resolve(arg("out", join(HERE, "play-hands.json")));

// mulberry32: tiny seeded PRNG so the fixture is reproducible.
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const read = (name) => JSON.parse(readFileSync(join(PACK, name), "utf8"));
const catalog = read("catalog.json");
const manifest = read("index.json");
const preflop = read("preflop.json");
const random = rng(SEED);

function preflopAction(hero) {
  const role = preflop.roles[hero === 1 ? "BTN" : "BB"];
  const action = role.actions.find((item) => item.kind !== "fold");
  if (!action) throw new Error("preflop role has no non-fold action");
  return action.code;
}

function weightedIndex(freqs) {
  const total = freqs.reduce((sum, value) => sum + value, 0);
  if (total <= 0) return Math.floor(random() * freqs.length);
  let pick = random() * total;
  for (let i = 0; i < freqs.length; i += 1) {
    pick -= freqs[i];
    if (pick < 0) return i;
  }
  return freqs.length - 1;
}

function walk(instance) {
  const steps = [{ node_path: "preflop", action: preflopAction(instance.hero) }];
  let path = "";
  for (let guard = 0; guard < 64; guard += 1) {
    if (Object.prototype.hasOwnProperty.call(instance.ends, path)) return steps;
    const node = instance.nodes[path];
    if (!node) return null; // off the scripted tree: skip this instance
    const index = weightedIndex(node.f || node.a.map(() => 1));
    steps.push({ node_path: path === "" ? "root" : path, action: node.a[index] });
    path = path === "" ? String(index) : `${path}.${index}`;
  }
  return null;
}

const hands = [];
const flops = manifest.flops.slice(0, FLOPS);
for (const { flop } of flops) {
  const solve = read(`${flop}.json`);
  const order = solve.instances.map((_, index) => index).sort(() => random() - 0.5);
  let taken = 0;
  for (const index of order) {
    if (taken >= PER_FLOP) break;
    const steps = walk(solve.instances[index]);
    if (!steps) continue;
    hands.push({ source_hand_id: `${catalog.id}/${flop}#${index}`, steps });
    taken += 1;
  }
}

const decisions = hands.reduce((sum, hand) => sum + hand.steps.length, 0);
writeFileSync(
  OUT,
  `${JSON.stringify(
    {
      solve_pack_id: catalog.id,
      content_hash: catalog.content_hash,
      generated_by: "loadtest/fixtures/build-play-fixture.mjs",
      params: { flops: flops.map((item) => item.flop), hands_per_flop: PER_FLOP, seed: SEED },
      hands,
    },
    null,
    0,
  )}\n`,
);
console.log(
  `wrote ${hands.length} hands (${decisions} decisions, ${(decisions / hands.length).toFixed(2)}/hand) ` +
    `over ${flops.length} flops to ${OUT}`,
);
