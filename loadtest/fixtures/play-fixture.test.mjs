// node --test loadtest/fixtures/play-fixture.test.mjs
//
// The play fixtures must match the committed solve pack: a re-solved pack
// changes the trees and a stale fixture 409s every decision (play.js also
// refuses at setup() on a content_hash mismatch, but only once a run starts).
// play-hands-25.json is the realistic load: every flop in the pack (#45).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const PACK = resolve(HERE, "..", "..", "solver", "pack", "srp-btn-bb");
const read = (path) => JSON.parse(readFileSync(path, "utf8"));
const catalog = read(join(PACK, "catalog.json"));
const manifest = read(join(PACK, "index.json"));
const PACK_FLOPS = manifest.flops.map((f) => f.flop);

function flopsOf(fixture) {
  const counts = new Map();
  for (const hand of fixture.hands) {
    const m = /^(.+)\/([2-9TJQKA][cdhs]{1}[2-9TJQKA][cdhs][2-9TJQKA][cdhs])#(\d+)$/.exec(hand.source_hand_id);
    assert.ok(m, `bad source_hand_id ${hand.source_hand_id}`);
    assert.equal(m[1], catalog.id);
    counts.set(m[2], (counts.get(m[2]) || 0) + 1);
  }
  return counts;
}

for (const [file, expectedFlops] of [
  ["play-hands.json", PACK_FLOPS.slice(0, 6)],
  ["play-hands-25.json", PACK_FLOPS],
]) {
  test(`${file} is fresh against the committed pack (content_hash, pack id)`, () => {
    const fixture = read(join(HERE, file));
    assert.equal(fixture.content_hash, catalog.content_hash, `${file} is stale: rebuild with build-play-fixture.mjs`);
    assert.equal(fixture.solve_pack_id, catalog.id);
  });

  test(`${file} covers exactly ${expectedFlops.length} pack flops, 20 hands each`, () => {
    const fixture = read(join(HERE, file));
    assert.deepEqual(fixture.params.flops, expectedFlops);
    const counts = flopsOf(fixture);
    assert.deepEqual([...counts.keys()].sort(), [...expectedFlops].sort());
    for (const flop of expectedFlops) assert.equal(counts.get(flop), 20, flop);
  });
}

test("the 25-flop fixture really is the whole pack", () => {
  assert.equal(PACK_FLOPS.length, 25);
});
