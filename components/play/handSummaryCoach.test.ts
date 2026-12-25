import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { DecisionExplanation, HandSummary } from "./HandSummary";
import { HandReview } from "./HandReview";
import type { CoachClient, CoachExplanation, CoachRowView } from "@/lib/play/coach";
import { buildReviewFromHistory } from "@/lib/play/review";
import type { PlayDecisionReview, PlayHandReview } from "@/lib/play/api";

/**
 * #59 — the coach's explanation inside the saved-hand review.
 *
 * Static rendering runs no effects, so the async states cannot come out of
 * `HandSummary` itself here. They are rendered one at a time through the
 * presentational `DecisionExplanation`, which `HandSummary` feeds from the
 * pure `coachRowView` (tested in `lib/play/coach.test.ts`).
 */

const noop = () => {};
const AI: CoachExplanation = {
  text: "Checking keeps your weaker pairs in your range.",
  source: "llm",
  ai: true,
  cached: false,
};
const TEMPLATE: CoachExplanation = {
  text: "You checked; the solver prefers check here.",
  source: "template",
  ai: false,
  cached: true,
};

const render = (view: CoachRowView, explanation?: CoachExplanation) =>
  renderToStaticMarkup(
    h(DecisionExplanation, { view, explanation, onExplain: noop, onRetry: noop })
  );

test("explanation: hidden renders nothing at all", () => {
  assert.equal(render("hidden"), "");
});

test("explanation: idle offers one Explain button", () => {
  const html = render("idle");
  assert.match(html, /<button[^>]*type="button"[^>]*>Explain this decision<\/button>/);
  assert.match(html, /aria-live="polite"/);
});

test("explanation: loading keeps the button, disabled for AT, with a hint", () => {
  const html = render("loading");
  assert.match(html, /<button[^>]*aria-disabled="true"[^>]*>Explaining…<\/button>/);
  assert.match(html, /aria-busy="true"/);
  assert.match(html, /This can take a few seconds\./);
  assert.doesNotMatch(html, /Explain this decision/);
});

test("explanation: AI text carries a visible AI-written label and footnote", () => {
  const html = render("ok", AI);
  assert.match(html, />AI-written</);
  assert.ok(html.includes(AI.text));
  assert.match(html, /Written by an AI model from this decision&#x27;s graded facts\./);
  assert.match(html, /Coach/);
});

test("explanation: template text is a Summary and never says AI-written", () => {
  const html = render("ok", TEMPLATE);
  assert.match(html, />Summary</);
  assert.ok(html.includes(TEMPLATE.text));
  assert.doesNotMatch(html, /AI-written/);
  assert.doesNotMatch(html, /Written by an AI model/);
});

test("explanation: a failure says so and offers Try again", () => {
  const html = render("failed");
  assert.match(html, /Couldn(&#x27;|’)t load an explanation right now\./);
  assert.match(html, /<button[^>]*type="button"[^>]*>Try again<\/button>/);
});

test("explanation: not_found is a neutral line with no button", () => {
  const html = render("not_found");
  assert.match(html, /No explanation is available for this decision\./);
  assert.doesNotMatch(html, /<button/);
});

test("explanation: model text is rendered as text, never as markup", () => {
  const evil = "<img src=x onerror=alert(1)><script>alert(2)</script>";
  const html = render("ok", { ...AI, text: evil });
  assert.ok(html.includes("&lt;img"));
  assert.ok(html.includes("&lt;script&gt;"));
  assert.doesNotMatch(html, /<script/);
  assert.doesNotMatch(html, /<img/);
});

test("explanation: neither review component ever injects raw HTML", () => {
  for (const file of ["HandSummary.tsx", "HandReview.tsx"]) {
    const source = readFileSync(path.join(import.meta.dirname, file), "utf8");
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/, file);
  }
});

/* ------------------------------------------------------------------ *
 * Task 8 — wiring: HandSummary and HandReview
 * ------------------------------------------------------------------ */

const decisionRow = (id: string, index: number): PlayDecisionReview =>
  ({
    id, hand_id: "h1", client_decision_id: `c${index}`, attempt_id: 1,
    solve_pack_id: "pack", decision_index: index, solve_node_id: `pack/Ts9s5h#${index}`,
    street: "flop", position: "BB", spot: "srp-btn-bb", stack_depth_bb: 100,
    board_cards: ["Ts", "9s", "5h"], board_texture: "wet", hand_class: "pair",
    action_context: { pot_bb: 5.5, to_call_bb: 0, behind_bb: 97.5 },
    chosen_action_code: "B18", grading_source: "solver", grading_status: "validated",
    grading_version: "v1", chosen_frequency: 0.2, ev_basis: "relative_to_best",
    chosen_ev_bb: null, best_ev_bb: null, ev_loss_bb: 0.3, verdict: "inaccuracy",
    is_correct: false, alternatives_complete: true, occurred_at: "", created_at: "",
    actions: [
      { decision_id: id, action_code: "X", ordinal: 0, action_label: "Check",
        action_kind: "check", amount_bb: null, frequency: 0.8, ev_bb: null,
        ev_delta_bb: 0, ev_loss_bb: 0, is_chosen: false, created_at: "" },
      { decision_id: id, action_code: "B18", ordinal: 1, action_label: "Bet 1.8bb",
        action_kind: "bet", amount_bb: 1.8, frequency: 0.2, ev_bb: null,
        ev_delta_bb: -0.3, ev_loss_bb: 0.3, is_chosen: true, created_at: "" },
    ],
  }) as PlayDecisionReview;

const HAND = {
  id: "h1", session_id: "s1", client_hand_id: "ch1", source_hand_id: "src",
  solve_pack_id: "pack", status: "completed", hand_index: 0, hero_position: "BB",
  opponent_positions: ["BTN"], spot: "srp-btn-bb", stack_depth_bb: 100,
  starting_street: "preflop", starting_node_id: "n", hero_cards: ["7h", "7d"],
  opponent_cards: {}, initial_board_cards: ["Ts", "9s", "5h"], runout_cards: [],
  action_history_snapshot: [], deal_snapshot: {}, result_snapshot: null,
  started_at: "", last_activity_at: "", completed_at: "", abandoned_at: null,
  decisions: [decisionRow("d1", 1), decisionRow("d2", 2)],
} as unknown as PlayHandReview;

/** A client that would say yes to everything — static render must still show nothing. */
const eagerClient: CoachClient = {
  explain: async () => ({ kind: "ok", ...AI }),
  status: async () => true,
  isUnavailable: () => false,
};

test("wiring: HandSummary without a coach (the live PlayShell path) has no coach UI", () => {
  const html = renderToStaticMarkup(h(HandSummary, { model: buildReviewFromHistory(HAND) }));
  assert.doesNotMatch(html, /Explain/);
  assert.doesNotMatch(html, /AI-written/);
  assert.doesNotMatch(html, /aria-live/);
});

test("wiring: HandSummary with a coach draws nothing until the status check answers", () => {
  const html = renderToStaticMarkup(
    h(HandSummary, { model: buildReviewFromHistory(HAND), coach: eagerClient })
  );
  assert.doesNotMatch(html, /Explain/);
  assert.doesNotMatch(html, /aria-live/);
});

test("wiring: HandReview renders a saved hand with no coach UI on first paint", () => {
  const html = renderToStaticMarkup(h(HandReview, { review: HAND }));
  assert.match(html, /GTO score/);
  assert.doesNotMatch(html, /Explain/);
});

test("wiring: HandReview passes the page coach client to HandSummary", () => {
  // Static render cannot observe the prop, so pin it at the source: the
  // saved review is the one place the coach is wired in.
  const source = readFileSync(path.join(import.meta.dirname, "HandReview.tsx"), "utf8");
  assert.match(source, /<HandSummary[^>]*coach=\{coachClient\}/);
});

/* ------------------------------------------------------------------ *
 * PR #72 L1 (focus) and L2 (live region)
 * ------------------------------------------------------------------ */

/** The inner markup of every element carrying aria-live, nesting-aware. */
function liveRegions(html: string): string[] {
  const out: string[] = [];
  const open = /<(div|span|p)\b[^>]*aria-live="polite"[^>]*>/g;
  let m: RegExpExecArray | null;
  while ((m = open.exec(html))) {
    const tag = m[1];
    const re = new RegExp(`<${tag}\\b|</${tag}>`, "g");
    re.lastIndex = m.index + m[0].length;
    let depth = 1;
    let t: RegExpExecArray | null;
    while (depth > 0 && (t = re.exec(html))) depth += t[0].startsWith("</") ? -1 : 1;
    out.push(html.slice(m.index + m[0].length, re.lastIndex));
  }
  return out;
}

test("live region: buttons sit outside it, so only async results are announced", () => {
  for (const [view, ex] of [
    ["idle", undefined], ["loading", undefined], ["failed", undefined],
    ["not_found", undefined], ["ok", AI],
  ] as const) {
    const regions = liveRegions(render(view, ex));
    assert.ok(regions.length > 0, `${view} has a live region`);
    for (const r of regions) assert.doesNotMatch(r, /<button/, `${view}: no button inside a live region`);
  }
});

test("live region: idle has an empty region, so the first result is a change", () => {
  for (const r of liveRegions(render("idle"))) assert.equal(r.replace(/<[^>]+>/g, "").trim(), "");
});

test("live region: HandSummary remounts it per decision, so Prev/Next is silent", () => {
  const source = readFileSync(path.join(import.meta.dirname, "HandSummary.tsx"), "utf8");
  assert.match(source, /<DecisionExplanation\s+key=\{decisionId/);
});

test("focus: one button element persists across idle, loading and failed", () => {
  // React keeps a DOM node when its type and position are unchanged. The
  // markup before the button is identical in all three states, so the
  // focused button survives a failure (and a retry) instead of falling to
  // <body>.
  const prefix = (view: CoachRowView) => render(view).split("<button")[0];
  assert.equal(prefix("loading"), prefix("idle"));
  assert.equal(prefix("failed"), prefix("idle"));
});

test("focus: the not-found line can take focus, like the note", () => {
  assert.match(render("not_found"), /<p[^>]*tabindex="-1"[^>]*>No explanation is available/i);
  assert.match(render("ok", AI), /<div[^>]*tabindex="-1"[^>]*class="note"/i);
});
