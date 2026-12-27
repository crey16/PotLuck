/**
 * WHY a graded decision was good or bad, in words a beginner can follow.
 *
 * Pure and deterministic: every number is either stored with the decision or
 * exact pot-odds arithmetic on stored numbers. Nothing here is AI-written.
 *
 * Three rules:
 *
 * 1. **The solver exports costs, not motives.** The price of a call against
 *    the hand's equity is arithmetic and is stated plainly. Why a bet beats a
 *    check is an interpretation, and is worded as one ("usually").
 * 2. **Never force an agreement.** When equity and price point one way and
 *    the solver the other, the text says exactly that.
 * 3. **Unknown is not a reason.** No EV, no explanation. That includes nodes
 *    the opponent never reaches in the solve: the exporter writes them as 0
 *    equity with every loss 0, which grades every action "correct". They are
 *    described as having nothing to compare, never as good play.
 *
 * `potBb` is the pot AFTER the opponent's bet (what you win) and `toCallBb`
 * is what it costs you — the project-wide convention.
 */
import {
  DRAW_OUTS, bestHand, categoryOf, coreDraw, describeDraw, drawOuts, handName, parseCard, rankOf,
  type Card,
} from "../poker/engine";
import { requiredEquity } from "../poker/math";
import { handNotation } from "./preflop";
import type { ReviewAction, ReviewDecision } from "./review";
import { bbLossExact } from "./units";

export interface Term {
  term: string;
  meaning: string;
}

export interface DecisionReason {
  /** What the choice cost, or that it was right. */
  headline: string;
  /** The explanation: one to three sentences. */
  reason: string;
  /** A habit to take to the next hand. Null for a good decision. */
  takeaway: string | null;
  /** Poker terms used in `reason`, defined. */
  terms: Term[];
}

export type ReasonDecision = Pick<
  ReviewDecision,
  "street" | "board" | "potBb" | "toCallBb" | "actions" | "verdict" | "evLossBb" | "gradingSource"
> & { equity: number | null; toleranceBb: number | null };

export interface ReasonContext {
  heroCards: readonly string[];
  position: string;
}

const GLOSSARY: Record<string, string> = {
  overpair: "a pocket pair higher than every card on the board",
  "top pair": "one of your cards pairs the highest card on the board",
  "middle pair": "one of your cards pairs a middle card on the board",
  "bottom pair": "one of your cards pairs the lowest card on the board",
  "flush draw": "four cards of one suit, so one more makes a flush",
  "open-ended straight draw": "four cards in a row, so a card at either end makes a straight",
  "double gutshot": "two different ranks each fill a gap and make a straight",
  gutshot: "only one rank fills the gap to make a straight",
  button: "the seat that acts last on every street after the flop is dealt",
};

export interface HandDescription {
  /** "top pair", "king high", "two pair, Kings and Fives". */
  made: string;
  /** Only when the name and the counted outs agree. */
  draw: { name: string; outs: number } | null;
  terms: string[];
}

const RANK_WORD: Record<number, string> = {
  2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
  10: "ten", 11: "jack", 12: "queen", 13: "king", 14: "ace",
};

/** What the hero holds on this board, in the words a player would use. */
export function describeHolding(hero: Card[], board: Card[]): HandDescription {
  const all = [...hero, ...board];
  const score = bestHand(all);
  const category = categoryOf(score);
  const boardRanks = [...new Set(board.map(rankOf))].sort((a, b) => b - a);
  const [a, b] = hero.map(rankOf);
  const terms: string[] = [];
  let made: string;

  if (board.length === 5 && score === bestHand(board)) {
    made = "only the hand on the board, which your opponent shares";
  } else if (category === 0) {
    const high = Math.max(a, b);
    // A high card on the board belongs to both players, so it is not named.
    made = high > boardRanks[0] ? `no pair, just ${RANK_WORD[high]} high` : "no pair";
  } else if (category === 1) {
    if (a === b) {
      if (a > boardRanks[0]) {
        made = "an overpair";
        terms.push("overpair");
      } else {
        made = `a pocket pair of ${plural(a)}`;
      }
    } else {
      const paired = [a, b].find((rank) => boardRanks.includes(rank));
      if (paired === undefined) {
        made = "no pair of your own (the pair is on the board)";
      } else {
        const place =
          paired === boardRanks[0] ? "top pair"
          : paired === boardRanks[boardRanks.length - 1] ? "bottom pair"
          : "middle pair";
        made = place;
        terms.push(place);
      }
    }
  } else {
    const name = handName(all);
    made = category === 4 || category === 5 || category === 8 ? withArticle(name) : lower(name);
    const boardPair = category === 2 && a !== b ? pairedRank(board) : null;
    if (boardPair !== null) made += ` (the ${plural(boardPair)} are on the board)`;
  }

  let draw: HandDescription["draw"] = null;
  if (board.length < 5 && category <= 1) {
    const name = coreDraw(describeDraw(hero, board));
    const outs = drawOuts(hero, board).length;
    if (name && DRAW_OUTS[name] === outs) {
      draw = { name, outs };
      terms.push(...name.split(" + "));
    }
  }
  return { made, draw, terms };
}

const pairedRank = (board: Card[]): number | null => {
  const ranks = board.map(rankOf);
  return ranks.find((rank, i) => ranks.indexOf(rank) !== i) ?? null;
};
const plural = (rank: number): string => RANK_WORD[rank] + (rank === 6 ? "es" : "s");
const lower = (text: string): string => text.toLowerCase();
const withArticle = (text: string): string =>
  /^an? /i.test(text) ? lower(text) : `${/^[aeiou]/i.test(text) ? "an" : "a"} ${lower(text)}`;

const bb1 = (value: number): string => `${Number(value.toFixed(1))}bb`;
/** "yours wins about 59% of the time", without printing 0% or 100%. */
function winsText(equity: number): string {
  const start = "Against the hands your opponent can have here, yours";
  if (equity < 0.01) return `${start} almost never wins`;
  if (equity > 0.99) return `${start} almost always wins`;
  return `${start} wins about ${pct(equity)} of the time`;
}
const pct = (fraction: number): string => `${Math.round(fraction * 100)}%`;

type Kind = "fold" | "check" | "call" | "bet" | "raise";

/** An all-in is a bet when nobody has bet yet, and a raise when somebody has. */
function kindOf(action: ReviewAction, facingBet: boolean): Kind {
  const code = action.code[0]?.toUpperCase();
  if (code === "F") return "fold";
  if (code === "X") return "check";
  if (code === "C") return "call";
  if (code === "B") return "bet";
  if (code === "A" && !facingBet) return "bet";
  return "raise"; // "R…", "A…" facing a bet; preflop "r"
}

const GERUND: Record<Kind, string> = {
  fold: "Folding", check: "Checking", call: "Calling", bet: "Betting", raise: "Raising",
};
const lowerGerund = (kind: Kind): string => GERUND[kind].toLowerCase();

/**
 * The best action to talk about. Costs are stored in 0.05bb steps, so ties
 * happen; the solver's frequency says which of the tied actions it plays.
 */
function bestAction(actions: ReviewAction[]): ReviewAction | null {
  const best = actions.filter((action) => action.isBest);
  if (best.length === 0) return null;
  return best.reduce((top, action) => (action.frequency > top.frequency ? action : top));
}

export function explainDecision(
  decision: ReasonDecision,
  context: ReasonContext
): DecisionReason | null {
  if (decision.verdict === "ungraded" || decision.evLossBb === null) return null;
  if (decision.gradingSource !== "solver") return null;
  const chosen = decision.actions.find((action) => action.isChosen);
  const best = bestAction(decision.actions);
  if (!chosen || !best || context.heroCards.length !== 2) return null;

  if (isUnreached(decision)) {
    return {
      headline: "No real comparison here.",
      reason:
        "In the solution, your opponent almost never plays a hand this way, so every option " +
        "shows the same result. Don't read much into this one.",
      takeaway: null,
      terms: [],
    };
  }

  const good = decision.verdict === "correct" || decision.verdict === "acceptable";
  const facingBet = decision.street === "preflop" || (decision.toCallBb ?? 0) > 0;
  const chosenKind = kindOf(chosen, facingBet);
  const bestKind = kindOf(best, facingBet);
  const parts =
    decision.street === "preflop"
      ? preflopReason(decision, context, bestKind, good)
      : postflopReason(decision, context, chosenKind, bestKind, good);
  if (!parts) return null;

  return {
    headline: headline(decision, chosen.code[0] === "A" ? "Going all in" : GERUND[chosenKind], good),
    reason: parts.reason,
    takeaway: good ? null : parts.takeaway,
    terms: [...new Set(parts.terms)]
      .filter((term) => GLOSSARY[term] !== undefined)
      .map((term) => ({ term, meaning: GLOSSARY[term] })),
  };
}

/**
 * Preflop: the solve cannot separate the options, whichever one was picked.
 * The second test covers a small loss just past the margin that the grading
 * bands still call correct; arguing for the other option would contradict it.
 */
function isTooClose(decision: ReasonDecision): boolean {
  const { toleranceBb, actions, evLossBb } = decision;
  if (toleranceBb === null) return false;
  return actions.every((action) => action.evLossBb <= toleranceBb) || (evLossBb ?? 0) > 0;
}

/** The exporter's ceiling: 255 steps of 0.05bb. */
const MAX_EXPORTED_LOSS_BB = 12.75;

/** See rule 3 in the header. */
export function isUnreached(
  decision: Pick<ReasonDecision, "street" | "equity" | "actions">
): boolean {
  return (
    decision.street !== "preflop" &&
    decision.equity === 0 &&
    decision.actions.every((action) => action.evLossBb === 0)
  );
}

function headline(decision: ReasonDecision, did: string, good: boolean): string {
  const loss = decision.evLossBb ?? 0;
  if (!good) {
    // The postflop export tops out here, so the true cost may be higher.
    const floor = decision.street !== "preflop" && loss >= MAX_EXPORTED_LOSS_BB ? "at least " : "";
    return `${did} gave up ${floor}${bbLossExact(loss)} on average.`;
  }
  if (decision.verdict === "acceptable") return `${did} is fine here.`;
  if (isTooClose(decision)) return "Too close to call.";
  return `${did} was a good choice.`;
}

interface Parts {
  reason: string;
  takeaway: string;
  terms: string[];
}

/* ------------------------------------------------------------ preflop */

/** Facts about the two cards themselves. No strength ranking is claimed. */
function preflopCards(cards: readonly string[]) {
  const [first, second] = cards.map((card) => parseCard(card));
  const hi = Math.max(rankOf(first), rankOf(second));
  const lo = Math.min(rankOf(first), rankOf(second));
  return {
    hi, lo,
    suited: cards[0][1] === cards[1][1],
    // An ace also plays low, so A5 can make a straight.
    gap: hi === 14 && lo <= 5 ? lo - 1 : hi - lo,
  };
}

const list = (items: string[]): string =>
  items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;

/** What the hand has going for it: "KTo has two high cards." */
function strengths(hand: string, cards: readonly string[]): string {
  const { hi, lo, suited, gap } = preflopCards(cards);
  if (hi === lo) return `${hand} is already a pair, before any cards are dealt.`;
  const has: string[] = [];
  if (lo >= 10) has.push("two high cards");
  else if (hi >= 11) has.push(`${hi === 14 ? "an" : "a"} ${RANK_WORD[hi]} for a high card`);
  if (suited) has.push("matching suits that can make a flush");
  if (gap <= 3 && lo < 10) has.push("cards close enough to make a straight");
  return has.length ? `${hand} has ${list(has)}.` : `${hand} has little, but just enough here.`;
}

/** What holds it back: "J4o has mismatched suits and a low second card." */
function weaknesses(hand: string, cards: readonly string[]): string {
  const { hi, lo, suited, gap } = preflopCards(cards);
  if (hi === lo) return `${hand} is a small pair that is easily beaten once bigger cards come.`;
  const has: string[] = [];
  if (!suited) has.push("mismatched suits");
  if (gap > 3) has.push("cards too far apart to make straights easily");
  if (hi < 11) has.push("no high card");
  else if (lo < 10) has.push("a weak second card");
  return has.length ? `${hand} has ${list(has)}.` : `${hand} just misses here.`;
}

const BLINDS_AND_OPEN_POT = 4; // 2.5 open + 0.5 dead small blind + 1 big blind
const BB_CALL = 1.5;

function preflopReason(
  decision: ReasonDecision, context: ReasonContext, best: Kind, good: boolean
): Parts | null {
  const hand = handNotation(context.heroCards.join(""));
  const strong = strengths(hand, context.heroCards);
  const weak = weaknesses(hand, context.heroCards);
  if (good && isTooClose(decision)) {
    const gap = Math.max(...decision.actions.map((action) => action.evLossBb));
    return {
      reason:
        `The gap between your options with ${hand} is about ${bbLossExact(gap)}, ` +
        "too small for this solution to separate reliably, so either choice is fine.",
      takeaway: "",
      terms: [],
    };
  }

  if (context.position === "BTN") {
    if (best !== "fold") {
      return {
        reason:
          `Everyone folded to you, so only the big blind can call. ${strong} ` +
          "You also act last on every later street, which makes the hand easier to play.",
        takeaway: "When everyone folds to you on the button, look for reasons to raise before you fold.",
        terms: ["button"],
      };
    }
    return {
      reason: `${weak} Even with only the big blind left to beat, raising it loses chips on average. Folding costs nothing.`,
      takeaway: "Acting last helps, but it cannot rescue the weakest hands.",
      terms: [],
    };
  }

  const need = pct(requiredEquity(BLINDS_AND_OPEN_POT, BB_CALL));
  const price =
    `You already have 1bb in, so calling costs ${bb1(BB_CALL)} more to win ${bb1(BLINDS_AND_OPEN_POT)}. ` +
    `At that price you only need to win about ${need} of the time.`;
  if (best !== "fold") {
    return {
      reason: `${price} ${strong}`,
      takeaway: "In the big blind you get a discount, so check the price before folding.",
      terms: [],
    };
  }
  return {
    reason: `${price} But ${weak} You also act first on every later street, which makes it harder to win your share.`,
    takeaway: "A cheap call still loses chips when the hand rarely makes anything strong.",
    terms: [],
  };
}

/* ----------------------------------------------------------- postflop */

function postflopReason(
  decision: ReasonDecision, context: ReasonContext, chosen: Kind, best: Kind, good: boolean
): Parts | null {
  if (decision.equity === null || decision.board.length < 3) return null;
  // With cards to come nobody is at exactly 0%: a missing value, not a fact.
  if (decision.equity === 0 && decision.street !== "river") return null;
  const holding = describeHolding(
    context.heroCards.map(parseCard),
    decision.board.map(parseCard)
  );
  const have =
    `You have ${holding.made}` +
    (holding.draw ? ` and ${withArticle(holding.draw.name.replace(" + ", " and a ").replace("a open", "an open"))} (${holding.draw.outs} cards complete it)` : "");
  const facingBet = (decision.toCallBb ?? 0) > 0 && decision.potBb !== null;
  // A right answer that is not the solver's favourite: arguing for the other
  // option under "good choice" would contradict the verdict.
  if (good && chosen !== best) {
    return {
      reason:
        `${have}. ${GERUND[chosen]} and ${lowerGerund(best)} are worth nearly the same here, ` +
        "so either is fine.",
      takeaway: "",
      terms: holding.terms,
    };
  }
  const parts = facingBet
    ? facingBetReason(decision, chosen, best, good, have, holding)
    : openActionReason(decision.equity, decision.street === "river", chosen, best, good, have, holding);
  return { ...parts, terms: holding.terms };
}

const BARELY = "Before the river, meeting the price is not always enough. Think about the bets still to come.";

/** Equity and price this close are a coin flip, not a lesson. */
const CLOSE = 0.03;

function facingBetReason(
  decision: ReasonDecision, chosen: Kind, best: Kind, good: boolean, have: string,
  holding: HandDescription
): Omit<Parts, "terms"> {
  const equity = decision.equity!;
  const need = requiredEquity(decision.potBb!, decision.toCallBb!);
  const river = decision.street === "river";
  const cost = bb1(decision.toCallBb!);
  const pot = bb1(decision.potBb!);
  const price =
    `${have}. Calling costs ${cost} to win ${pot}, so it needs to win about ${pct(need)} of the time. `;
  const wins = winsText(equity);
  const enough = equity >= need;
  const close = Math.abs(equity - need) < CLOSE;

  // The answer is about folding or continuing: the price is the lesson.
  if (best === "fold") {
    if (close && !river) {
      return {
        reason:
          `${price}${wins}, about break-even. The solver still folds, usually because more ` +
          "betting is coming and a hand like this often has to give up before the end.",
        takeaway: BARELY,
      };
    }
    if (close) {
      return {
        reason: `${price}${wins}, ${enough ? "right at" : "just short of"} the price. That makes folding slightly better.`,
        takeaway: "Compare how often you win with the price. When they are nearly equal, little is at stake.",
      };
    }
    if (!enough) {
      return {
        reason: `${price}${wins}, which is not enough.`,
        takeaway: "Compare how often you win with the price. If you win less often than that, fold.",
      };
    }
    return {
      reason:
        `${price}${wins}, so the price alone looks good enough. The solver still folds` +
        (river
          ? ", so treat this one as a close exception."
          : ", usually because more betting is coming and a hand like this often has to give up before the end."),
      takeaway: BARELY,
    };
  }

  if (chosen === "fold" || (good && chosen === "call" && best === "call")) {
    if (enough) {
      return {
        reason: `${price}${wins}, ${close ? "just enough" : "comfortably enough"}.`,
        takeaway: "Compare how often you win with the price before you fold.",
      };
    }
    return {
      reason:
        `${price}${wins}, a little short on its own. The solver still continues` +
        (holding.draw && !river
          ? ", usually because hitting your draw can win extra bets later."
          : best === "raise"
            ? " by raising, which can also win when your opponent folds."
            : river
              ? ", so treat this one as very close."
              : ", usually because later cards and bets give the hand extra ways to win."),
      takeaway: "The price is the starting point. Chances to win more later can make up a small gap.",
    };
  }

  // Continuing is right either way: the lesson is call against raise.
  if (best === "raise" && chosen === "raise" && !good) {
    return {
      reason: `${have}. ${wins}. Raising is right, but a different size makes more here.`,
      takeaway: "Pick the raise size as carefully as the decision to raise.",
    };
  }
  if (best === "raise") return { reason: `${have}. ${raiseCase(equity, wins)}`, takeaway: RAISE_TAKEAWAY };
  return {
    reason:
      `${have}. ${wins}. Calling makes more than raising here, usually because a raise folds out the ` +
      "hands you beat and keeps in the ones that beat you.",
    takeaway: "Before raising, ask which worse hands would still call.",
  };
}

const RAISE_TAKEAWAY = "Raise when worse hands will call, or when better hands might fold.";

function raiseCase(equity: number, wins: string): string {
  if (equity >= 0.6) {
    return `${wins}, so raising usually gets more chips in while you are ahead.`;
  }
  return `${wins}. Raising adds a second way to win: your opponent may fold.`;
}

function openActionReason(
  equity: number, river: boolean, chosen: Kind, best: Kind, good: boolean, have: string,
  holding: HandDescription
): Omit<Parts, "terms"> {
  const wins = winsText(equity);
  const strong = equity >= 0.6;
  const weak = equity < 0.4;

  if (best !== "check" && chosen !== "check" && !good) {
    return {
      reason: `${have}. ${wins}. Betting is right, but a different size makes more here.`,
      takeaway: "Pick the bet size as carefully as the decision to bet.",
    };
  }
  if (best !== "check") {
    return {
      reason:
        `${have}. ${wins}. ` +
        (strong
          ? "Betting usually makes more because worse hands can call and pay you."
          : weak
            ? holding.draw && !river
              ? "Betting usually makes more because your opponent may fold, and you can still hit your draw if they call."
              : "Betting usually makes more because you rarely win by checking, and a bet can make better hands fold."
            : river
              ? "Betting usually makes more because some worse hands will call and some better hands may fold."
              : "Betting usually makes more because it charges hands that could still catch up and can win the pot at once."),
      takeaway: strong
        ? "With a strong hand, ask which worse hands would pay you."
        : "A bet can win two ways: the best hand, or a fold.",
    };
  }
  return {
    reason:
      `${have}. ${wins}. ` +
      (strong
        ? "Checking still makes more here, usually because few worse hands would call a bet, and a check lets your opponent bluff."
        : weak
          ? "Checking costs nothing. A bet here usually gets called by better hands too often to work."
          : "That is a middling hand: a bet usually folds out the hands you beat and gets called by the ones you don't."),
    takeaway: "Before betting, name the worse hands that call or the better hands that fold. If there are none, check.",
  };
}

/** The whole reason as plain text, for the note's screen-reader and AI uses. */
export const reasonText = (reason: DecisionReason): string =>
  [reason.headline, reason.reason, reason.takeaway].filter(Boolean).join(" ");
