import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { HandReview } from "./HandReview";
import { PlayTabs } from "./PlayTabs";
import { HandRow } from "./RecentHands";
import type { PlayActionReview, PlayDecisionReview, PlayHandReview } from "@/lib/play/api";

const action = (code: string, label: string, loss: number, chosen: boolean): PlayActionReview => ({
  decision_id: "d", action_code: code, ordinal: 0, action_label: label, action_kind: "x",
  amount_bb: null, frequency: loss === 0 ? 1 : 0, ev_bb: null, ev_delta_bb: null,
  ev_loss_bb: loss, is_chosen: chosen, created_at: "",
});

const preflop = {
  id: "d1", decision_index: 0, solve_node_id: "preflop", street: "preflop", board_cards: [],
  action_context: { ev_standard_error_bb: 0.309 }, chosen_action_code: "r",
  grading_source: "solver", grading_status: "graded", verdict: "correct", ev_loss_bb: 0,
  alternatives_complete: true,
  actions: [action("r", "Raise to 2.5bb", 0, true), action("f", "Fold", 1.02, false)],
} as unknown as PlayDecisionReview;

const flop = {
  ...preflop, id: "d2", decision_index: 1, solve_node_id: "0", street: "flop",
  board_cards: ["Js", "Td", "8h"], action_context: { equity: 0.592, pot_bb: 7.3, to_call_bb: 1.8 },
  chosen_action_code: "F", verdict: "blunder", ev_loss_bb: 2.5,
  actions: [action("F", "Fold", 2.5, true), action("C", "Call", 0, false)],
} as unknown as PlayDecisionReview;

const hand = (over: Partial<PlayHandReview> = {}): PlayHandReview => ({
  id: "h1", session_id: "s", client_hand_id: "c", source_hand_id: "src",
  solve_pack_id: "potluck:m87a:srp-btn-bb:v2", status: "completed", hand_index: 0,
  hero_position: "BTN", opponent_positions: ["BB"], spot: "srp-btn-bb", stack_depth_bb: 100,
  starting_street: "preflop", starting_node_id: "", hero_cards: ["Ks", "Th"],
  opponent_cards: {}, initial_board_cards: ["Js", "Td", "8h"], runout_cards: [],
  action_history_snapshot: [], deal_snapshot: {}, result_snapshot: null,
  started_at: "2026-12-27T00:00:00Z", last_activity_at: "", completed_at: null, abandoned_at: null,
  decision_count: 2, blunder_count: 1, total_ev_loss_bb: 2.5, decisions: [preflop, flop], ...over,
});
const render = (review: PlayHandReview) =>
  renderToStaticMarkup(h(HandReview, { review, onAbandon: () => {}, onComplete: () => {} }));
/** Everything a player sees before opening Technical details. */
const visible = (html: string) => html.slice(0, html.indexOf("<details"));

test("the saved review opens on the mistake with its reason showing", () => {
  const html = visible(render(hand()));
  assert.match(html, /Decision 2 of 2/);
  assert.match(html, /You have middle pair/);
  assert.match(html, /Next time:/);
  // GET /hands/{id} carries no aggregate counts; the review must not claim zero.
  const bare = hand({ decision_count: undefined, blunder_count: undefined });
  assert.doesNotMatch(visible(render(bare)), /No decisions/);
});

test("internals stay behind Technical details, which is closed", () => {
  const html = render(hand({ status: "incomplete" }));
  assert.doesNotMatch(visible(html), /solve pack|validate|abandon|srp-btn-bb/i);
  assert.match(visible(html), /You left this hand before the end/);
  assert.match(html, /<details class="[^"]*">/); // no `open`
  assert.match(html.slice(html.indexOf("<details")), /Mark as finished/);
});

test("a history row says what the hand cost", () => {
  const row = (over: Partial<PlayHandReview>) =>
    renderToStaticMarkup(h(HandRow, { hand: hand(over) }));
  assert.match(row({}), /1 blunder · −2\.50bb EV/);
  assert.match(row({ blunder_count: 0, total_ev_loss_bb: 0 }), /No EV lost/);
  assert.match(row({ status: "incomplete" }), /Unfinished/);
});

test("both ways into play are always offered", () => {
  for (const active of ["new", "history"] as const) {
    const html = renderToStaticMarkup(h(PlayTabs, { active }));
    assert.match(html, /href="\/play"/);
    assert.match(html, /href="\/play\/history"/);
  }
});
