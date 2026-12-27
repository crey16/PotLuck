import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

import { parseCard } from "../poker/engine";
import { preflopDecision, type PreflopPack } from "./preflop";
import { describeHolding, explainDecision, isUnreached, type DecisionReason } from "./reason";
import { buildHandReview, openingDecision, type ReviewAction, type ReviewDecision } from "./review";
import type { SolveFile } from "./types";

const PACK = path.join(process.cwd(), "solver/pack/srp-btn-bb");
const cards = (text: string) => text.split(" ").map(parseCard);
const holding = (hero: string, board: string) => describeHolding(cards(hero), cards(board));

function action(code: string, evLossBb: number, extra: Partial<ReviewAction> = {}): ReviewAction {
  return {
    code, label: code, frequency: evLossBb === 0 ? 1 : 0, evLossBb,
    isChosen: false, isBest: evLossBb === 0, isMixed: false, ...extra,
  };
}

/** Jh4h on JsTd8h facing 1.8bb into 7.3bb: real numbers from the pack. */
function facing(over: Partial<ReviewDecision> = {}): ReviewDecision {
  return {
    index: 0, street: "flop", key: "0", gradingSource: "solver", board: ["Js", "Td", "8h"],
    potBb: 7.3, toCallBb: 1.8, behindBb: 97.5,
    actions: [action("F", 2.5, { isChosen: true }), action("C", 0), action("R45", 0.3)],
    chosenLabel: "Fold", verdict: "blunder", evLossBb: 2.5, equity: 0.592, toleranceBb: null,
    replayPrefix: null, ...over,
  };
}
const HERO = { heroCards: ["Jh", "4h"], position: "BB" };

test("holdings are named from the hero's cards, not the board's", () => {
  assert.equal(holding("Jh 4h", "Js Td 8h").made, "top pair");
  assert.equal(holding("Th 4h", "Js Td 8c").made, "middle pair");
  assert.equal(holding("8h 4h", "Js Td 8c").made, "bottom pair");
  assert.equal(holding("Qh Qd", "Js Td 8c").made, "an overpair");
  assert.match(holding("Ah 4d", "Js Jd 8c").made, /pair is on the board/);
  assert.match(holding("8h 4d", "Js Jd 8c").made, /jacks are on the board/);
  assert.equal(holding("Jh 8h", "Ks 4d 3c").made, "no pair");
  assert.match(holding("2h 3d", "As Ks Qs Js Ts").made, /opponent shares/);
});

test("a draw is named only with the outs the evaluator counted", () => {
  assert.deepEqual(holding("Ah 4h", "Kh 9h 2c").draw, { name: "flush draw", outs: 9 });
  assert.equal(holding("Ah 4h", "Kh 9h 2c 7d 3s").draw, null);
});

test("folding against a good price explains the price and the equity", () => {
  const reason = explainDecision(facing(), HERO)!;
  assert.equal(reason.headline, "Folding gave up 2.5bb on average.");
  assert.match(reason.reason, /top pair/);
  assert.match(reason.reason, /costs 1\.8bb to win 7\.3bb/);
  assert.match(reason.reason, /about 20% of the time/); // 1.8 / 9.1
  assert.match(reason.reason, /about 59% of the time/);
  assert.deepEqual(reason.terms.map((t) => t.term), ["top pair"]);
});

test("when price and solver disagree the text says so", () => {
  const reason = explainDecision(
    facing({
      actions: [action("F", 0), action("C", 0.8, { isChosen: true })],
      equity: 0.31, evLossBb: 0.8,
    }),
    HERO
  )!;
  assert.match(reason.reason, /looks good enough\. The solver still folds/);
});

test("a spot the solve never reaches is never praised", () => {
  const spot = facing({
    actions: [action("F", 0), action("C", 0, { isChosen: true })],
    equity: 0, verdict: "correct", evLossBb: 0,
  });
  assert.equal(isUnreached(spot), true);
  assert.match(explainDecision(spot, HERO)!.headline, /No real comparison/);
});

test("ungraded and reference-graded decisions get no reason", () => {
  assert.equal(explainDecision(facing({ verdict: "ungraded" }), HERO), null);
  assert.equal(explainDecision(facing({ evLossBb: null }), HERO), null);
  assert.equal(explainDecision(facing({ gradingSource: "reference" }), HERO), null);
});

test("an opening all-in is a bet, not a raise", () => {
  const reason = explainDecision(
    facing({
      toCallBb: 0, actions: [action("X", 0), action("A690", 8.5, { isChosen: true })], evLossBb: 8.5,
    }),
    HERO
  )!;
  assert.match(reason.headline, /^Going all in gave up 8\.5bb/);
  assert.doesNotMatch(reason.reason, /[Rr]ais/);
});

test("preflop inside the margin of error is too close, whichever option was picked", () => {
  for (const chosen of ["r", "f"]) {
    const reason = explainDecision(
      facing({
        street: "preflop", board: [], potBb: null, toCallBb: null, equity: null,
        toleranceBb: 0.16, verdict: "correct", evLossBb: chosen === "r" ? 0.1 : 0,
        actions: [
          action("r", 0.1, { isChosen: chosen === "r" }), action("f", 0, { isChosen: chosen === "f" }),
        ],
      }),
      { heroCards: ["9s", "4s"], position: "BTN" }
    )!;
    assert.equal(reason.headline, "Too close to call.");
    assert.match(reason.reason, /about 0\.1bb, too small/);
  }
});

test("the review opens on the costliest mistake", () => {
  const at = (index: number, verdict: ReviewDecision["verdict"], evLossBb: number) =>
    facing({ index, verdict, evLossBb });
  const open = (decisions: ReviewDecision[]) => openingDecision({ decisions, streets: [] });
  assert.equal(open([at(0, "inaccuracy", 0.3), at(1, "correct", 0), at(2, "blunder", 2)]), 2);
  // Preflop loss inside the margin of error is graded correct: not a mistake.
  assert.equal(open([at(0, "correct", 0.4), at(1, "inaccuracy", 0.2)]), 1);
  assert.equal(open([at(0, "correct", 0), at(1, "correct", 0)]), 0);
});

/* Every action at every node of a sample of hands on every published flop. */
test("sweep: every published spot explains itself consistently", () => {
  const preflopPack = JSON.parse(
    readFileSync(path.join(PACK, "preflop.json"), "utf8")
  ) as PreflopPack;
  let seen = 0;

  const check = (d: ReviewDecision, reason: DecisionReason | null, where: string) => {
    seen += 1;
    if (!reason) {
      assert.ok(d.street !== "river" && d.equity === 0, `no reason at ${where}`);
      return;
    }
    const text = `${reason.headline} ${reason.reason} ${reason.takeaway ?? ""}`;
    assert.doesNotMatch(text, /undefined|NaN|null|\s{2}|\ba (open|over|eight)/, where);
    if (d.verdict === "inaccuracy" || d.verdict === "blunder") {
      assert.match(reason.headline, /gave up/, where);
      assert.ok(reason.takeaway, where);
    } else {
      assert.doesNotMatch(text, /gave up/, where);
      assert.equal(reason.takeaway, null, where);
    }
    if (d.street === "river") assert.doesNotMatch(text, /catch up|hit your draw|draw \(/, where);
    if (/not enough\./.test(text) && d.equity !== null) {
      assert.ok(d.equity < d.toCallBb! / (d.potBb! + d.toCallBb!), where);
    }
  };

  for (const file of readdirSync(PACK).filter((f) => /^[2-9TJQKA][shdc]/.test(f))) {
    const solve = JSON.parse(readFileSync(path.join(PACK, file), "utf8")) as SolveFile;
    for (const inst of solve.instances.slice(0, 12)) {
      const context = {
        heroCards: [inst.hand.slice(0, 2), inst.hand.slice(2)],
        position: inst.hero === 1 ? "BTN" : "BB",
      };
      const preflop = preflopDecision(preflopPack, inst.hero, inst.hand);
      for (const [key, node] of Object.entries(inst.nodes)) {
        const prefix = key === "" ? [] : key.split(".").map(Number);
        node.a.forEach((_, i) => {
          const model = buildHandReview({
            inst, flop: solve.flop, startPot: solve.pot, stack: solve.stack,
            chosen: [...prefix, i],
            preflop: { decision: preflop, chosenKey: preflop.options[i % 2].key },
          });
          const d = model.decisions[model.decisions.length - 1];
          const where = `${file} ${inst.hand} ${key}/${node.a[i]}`;
          check(d, explainDecision(d, context), where);
          check(model.decisions[0], explainDecision(model.decisions[0], context), `${where} preflop`);
        });
      }
    }
  }
  assert.ok(seen > 5000, `only ${seen} spots checked`);
});
