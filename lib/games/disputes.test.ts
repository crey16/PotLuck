import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  DISPUTE_OUTCOMES,
  REASON_MAX,
  canResolve,
  cleanText,
  disputableEntries,
  joinDisputes,
  openCount,
  reasonError,
  replacementCandidates,
  type DisputeResolutionRecord,
  type EntryDisputeRecord,
} from "./disputes";
import type { GroupPlayerRecord, SessionEntryRecord } from "./types";
import { DisputesPanel, type DisputesPanelProps } from "@/components/games/extras/Disputes";

/**
 * Disputes (#12). The decisions that matter are made in api/games_disputes.py
 * and pinned in api/test_games_disputes.py; these tests pin what the session
 * view SHOWS, which is where a dispute feature goes wrong quietly — an open
 * dispute nobody can see, a resolve button offered to someone the API will
 * refuse, or a ruling that looks like it edited the ledger.
 */

const ME = "u-me";
const OWNER = "u-owner";

function entry(id: number, over: Partial<SessionEntryRecord> = {}): SessionEntryRecord {
  return {
    id,
    session_id: "s1",
    player_id: "p1",
    direction: "in",
    kind: "buyin",
    amount_cents: 6000,
    occurred_at: `2026-12-01T21:0${id % 10}:00Z`,
    imported: false,
    created_by: OWNER,
    voided_at: null,
    ...over,
  };
}

function dispute(id: number, over: Partial<EntryDisputeRecord> = {}): EntryDisputeRecord {
  return {
    id,
    entry_id: 1,
    session_id: "s1",
    raised_by: ME,
    reason: "I bought in for $40, not $60",
    created_at: `2026-12-01T23:0${id % 10}:00Z`,
    ...over,
  };
}

function ruling(disputeId: number, over: Partial<DisputeResolutionRecord> = {}): DisputeResolutionRecord {
  return {
    id: disputeId * 10,
    dispute_id: disputeId,
    outcome: "rejected",
    note: null,
    replacement_entry_id: null,
    resolved_by: OWNER,
    resolved_at: `2026-12-02T10:0${disputeId % 10}:00Z`,
    ...over,
  };
}

const PLAYERS: GroupPlayerRecord[] = [
  { id: "p1", group_id: "g1", display_name: "Vishnu", claimed_by_user_id: ME, archived_at: null },
  { id: "p2", group_id: "g1", display_name: "Host", claimed_by_user_id: OWNER, archived_at: null },
];

/* ---------------------------------------------------------------- model */

test("outcome vocabulary is pinned (mirrored by the Python test)", () => {
  assert.deepEqual([...DISPUTE_OUTCOMES], ["upheld", "rejected", "withdrawn"]);
});

test("reason is measured after collapsing whitespace", () => {
  assert.equal(cleanText("  was   $40 \n "), "was $40");
  assert.ok(reasonError("  a ") !== null);
  assert.equal(reasonError("was $40"), null);
  assert.ok(reasonError("x".repeat(REASON_MAX + 1)) !== null);
  assert.equal(reasonError("x".repeat(REASON_MAX)), null);
});

test("open is derived from the absence of a ruling; open disputes sort first", () => {
  const views = joinDisputes(
    [dispute(1), dispute(2), dispute(3)],
    [ruling(2, { outcome: "upheld" })]
  );
  assert.deepEqual(
    views.map((v) => [v.id, v.status]),
    [
      [1, "open"],
      [3, "open"],
      [2, "upheld"],
    ]
  );
  assert.equal(openCount(views), 2);
});

test("disputable entries: live ones without my own open dispute", () => {
  const entries = [entry(1), entry(2), entry(3, { voided_at: "2026-12-01T22:00:00Z" })];
  const views = joinDisputes(
    [dispute(1, { entry_id: 1 }), dispute(2, { entry_id: 2, raised_by: OWNER })],
    []
  );
  // Entry 1: I already have an open one. Entry 3: voided. Entry 2: someone
  // else's dispute does not stop mine.
  assert.deepEqual(
    disputableEntries(entries, views, ME).map((e) => e.id),
    [2]
  );
  // Once mine is resolved I may raise again.
  const resolved = joinDisputes([dispute(1, { entry_id: 1 })], [ruling(1)]);
  assert.deepEqual(
    disputableEntries(entries, resolved, ME).map((e) => e.id),
    [1, 2]
  );
});

test("who may record which ruling mirrors the API", () => {
  assert.equal(canResolve({ outcome: "upheld", role: "owner", isRaiser: false }), true);
  assert.equal(canResolve({ outcome: "rejected", role: "admin", isRaiser: false }), true);
  assert.equal(canResolve({ outcome: "rejected", role: "member", isRaiser: true }), false);
  assert.equal(canResolve({ outcome: "withdrawn", role: "member", isRaiser: true }), true);
  assert.equal(canResolve({ outcome: "withdrawn", role: "owner", isRaiser: false }), false);
});

test("replacement candidates exclude the disputed entry and voided rows", () => {
  const entries = [entry(1, { voided_at: "x" }), entry(2), entry(3, { voided_at: "x" }), entry(4)];
  assert.deepEqual(replacementCandidates(entries, 1).map((e) => e.id), [2, 4]);
});

/* ---------------------------------------------------------------- render */

function props(over: Partial<DisputesPanelProps> = {}): DisputesPanelProps {
  return {
    myId: ME,
    myRole: "member",
    sessionStatus: "live",
    entries: [entry(1), entry(2, { kind: "cashout", direction: "out", amount_cents: 20000 })],
    players: PLAYERS,
    disputes: [],
    busy: false,
    error: null,
    onRaise: async () => true,
    onResolve: async () => true,
    ...over,
  };
}

const render = (p: DisputesPanelProps) => renderToStaticMarkup(h(DisputesPanel, p));

test("the panel is a blueprint frame, never a playing-card face", () => {
  const markup = render(props());
  assert.match(markup, /class="blueprint[ "]/);
  assert.doesNotMatch(markup, /class="card[ "]/);
});

test("no disputes: an empty state and a way to flag, no alarm", () => {
  const markup = render(props());
  assert.match(markup, /No disputes/);
  assert.match(markup, /Flag an entry/);
  assert.doesNotMatch(markup, /role="alert"/);
});

test("an open dispute is impossible to miss and says settle-up won't wait", () => {
  const markup = render(props({ disputes: joinDisputes([dispute(1)], []) }));
  assert.match(markup, /role="alert"/);
  assert.match(markup, /1 open dispute/);
  assert.match(markup, /settl/i);
  assert.match(markup, /I bought in for \$40, not \$60/);
  // Who raised it is shown by roster name.
  assert.match(markup, /Vishnu/);
});

test("a settled session's alert points at reopening, not at settle-up", () => {
  const markup = render(
    props({ sessionStatus: "settled", disputes: joinDisputes([dispute(1)], []) })
  );
  assert.match(markup, /reopen/i);
});

test("a member sees Withdraw on their own dispute and no ruling buttons", () => {
  const markup = render(props({ disputes: joinDisputes([dispute(1)], []) }));
  assert.match(markup, />Withdraw</);
  assert.doesNotMatch(markup, />Uphold</);
  assert.doesNotMatch(markup, />Reject</);
});

test("a member sees no action at all on someone else's dispute", () => {
  const markup = render(
    props({ disputes: joinDisputes([dispute(1, { raised_by: OWNER })], []) })
  );
  assert.doesNotMatch(markup, />Withdraw</);
  assert.doesNotMatch(markup, />Uphold</);
});

test("the owner sees Uphold and Reject, but not Withdraw on another's dispute", () => {
  const markup = render(
    props({ myId: OWNER, myRole: "owner", disputes: joinDisputes([dispute(1)], []) })
  );
  assert.match(markup, />Uphold</);
  assert.match(markup, />Reject</);
  assert.doesNotMatch(markup, />Withdraw</);
});

test("a resolved dispute shows its ruling, note and linked correction — and no actions", () => {
  const markup = render(
    props({
      myId: OWNER,
      myRole: "owner",
      entries: [entry(1, { voided_at: "2026-12-02T09:00:00Z" }), entry(5, { amount_cents: 4000 })],
      disputes: joinDisputes(
        [dispute(1)],
        [ruling(1, { outcome: "upheld", note: "recounted", replacement_entry_id: 5 })]
      ),
    })
  );
  assert.match(markup, /Upheld/);
  assert.match(markup, /recounted/);
  assert.match(markup, /\$40\.00/); // the replacement entry it links to
  assert.doesNotMatch(markup, />Uphold</);
  assert.doesNotMatch(markup, /role="alert"/);
});

test("a voided session with no disputes renders nothing, and offers no flag", () => {
  assert.equal(render(props({ sessionStatus: "void" })), "");
  const withHistory = render(
    props({ sessionStatus: "void", disputes: joinDisputes([dispute(1)], [ruling(1)]) })
  );
  assert.match(withHistory, /Rejected/);
  assert.doesNotMatch(withHistory, /Flag an entry/);
});
