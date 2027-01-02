/** The M10E loop must never relabel a pass that has already been solved (#9). */
import { strict as assert } from "node:assert";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { SUBGAMES, parsePlan, type Plan } from "./bvb";
import { CLASSES } from "./cfr";
import { writeNextPass } from "./m10e";

const plan = (x: number): Plan => {
  const row = () => new Float64Array(CLASSES.length).fill(x);
  return { sbOpen: row(), sbCall3: row(), sbJam: row(), bbCall: row(), bb3bet: row(), bbCallJam: row() };
};
const open0 = (dir: string) => parsePlan(readFileSync(join(dir, "plan.json"), "utf8")).sbOpen[0];

test("an unsolved pass is prepared, and can be prepared again", () => {
  const dir = join(mkdtempSync(join(tmpdir(), "m10e-")), "pass-5");
  assert.equal(writeNextPass(dir, plan(0.2)), true);
  assert.equal(writeNextPass(dir, plan(0.3)), true);
  assert.equal(open0(dir), 0.3);
  for (const key of ["srp", "threebet"] as const) {
    readFileSync(join(dir, "subgames", `${SUBGAMES[key].spot}.json`), "utf8");
  }
});

test("once any flop is solved, the plan it was solved with is kept", () => {
  const dir = join(mkdtempSync(join(tmpdir(), "m10e-")), "pass-5");
  writeNextPass(dir, plan(0.2));
  const ev = join(dir, "ev", SUBGAMES.threebet.spot);
  mkdirSync(ev, { recursive: true });
  writeFileSync(join(ev, "7c5c2d.ev.json"), "{}");
  const before = readFileSync(join(dir, "subgames", `${SUBGAMES.srp.spot}.json`), "utf8");
  assert.equal(writeNextPass(dir, plan(0.3)), false);
  assert.equal(open0(dir), 0.2);
  assert.equal(readFileSync(join(dir, "subgames", `${SUBGAMES.srp.spot}.json`), "utf8"), before);
});
