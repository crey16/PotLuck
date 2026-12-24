// Player self-entry (#14): what the panel shows, and to whom.
//
// The server decides what may be written (api/games_selfentry.py). These
// tests pin what the VIEWER IS SHOWN: the panel must not appear for anyone
// the server would refuse, must show only the viewer's own player, and must
// offer Undo only where the existing void flow would allow it.

import test from "node:test";
import assert from "node:assert/strict";
import {
  ENTRY_SOURCES,
  MAX_ENTRY_CENTS,
  canUndo,
  entryLabel,
  parseSelfAmount,
  selfEntryView,
  type SelfEntryContext,
  type SelfEntryRow,
} from "./selfentry";

const ME = "user-me";
const HOST = "user-host";

function row(over: Partial<SelfEntryRow>): SelfEntryRow {
  return {
    id: 1,
    player_id: "p-me",
    direction: "in",
    kind: "buyin",
    amount_cents: 6000,
    occurred_at: "2026-12-01T21:14:00Z",
    created_by: ME,
    entry_source: "self",
    voided_at: null,
    ...over,
  };
}

function ctx(over: Partial<SelfEntryContext> = {}): SelfEntryContext {
  return {
    sessionStatus: "live",
    player: { id: "p-me", display_name: "Pat" },
    seated: true,
    entries: [],
    ...over,
  };
}

test("vocabulary mirrors the API and migration", () => {
  assert.deepEqual([...ENTRY_SOURCES], ["ledger", "self"]);
  assert.equal(MAX_ENTRY_CENTS, 10_000_000);
});

test("hidden for signed-out, unclaimed, unseated or closed sessions", () => {
  assert.equal(selfEntryView(null, ctx()).visible, false);
  assert.equal(selfEntryView(ME, null).visible, false);
  assert.equal(selfEntryView(ME, ctx({ player: null })).visible, false);
  assert.equal(selfEntryView(ME, ctx({ seated: false })).visible, false);
  assert.equal(selfEntryView(ME, ctx({ sessionStatus: "settled" })).visible, false);
  assert.equal(selfEntryView(ME, ctx({ sessionStatus: "void" })).visible, false);
});

test("totals count only live rows of the viewer's own player", () => {
  const view = selfEntryView(
    ME,
    ctx({
      entries: [
        row({ id: 1, amount_cents: 6000 }),
        row({ id: 2, kind: "rebuy", amount_cents: 4000, created_by: HOST, entry_source: null }),
        row({ id: 3, amount_cents: 9999, voided_at: "2026-12-01T22:00:00Z" }),
        row({ id: 4, direction: "out", kind: "cashout", amount_cents: 12500 }),
        // A stray row for someone else must never be summed or listed.
        row({ id: 5, player_id: "p-other", amount_cents: 50000 }),
      ],
    })
  );
  assert.ok(view.visible);
  assert.equal(view.playerName, "Pat");
  assert.equal(view.inCents, 10000);
  assert.equal(view.outCents, 12500);
  assert.equal(view.netCents, 2500);
  assert.deepEqual(
    view.entries.map((e) => e.id),
    [1, 2, 3, 4]
  );
});

test("net is not shown until the player has cashed out", () => {
  const view = selfEntryView(ME, ctx({ entries: [row({})] }));
  assert.ok(view.visible);
  assert.equal(view.netCents, null);
});

test("Undo only on the viewer's own live entries in a live session", () => {
  assert.equal(canUndo(row({}), ME, "live"), true);
  // Entered by the host for me: the void flow refuses a plain member.
  assert.equal(canUndo(row({ created_by: HOST }), ME, "live"), false);
  assert.equal(canUndo(row({ voided_at: "2026-12-01T22:00:00Z" }), ME, "live"), false);
  assert.equal(canUndo(row({}), ME, "settled"), false);
  assert.equal(canUndo(row({}), null, "live"), false);
});

test("labels say who entered the row, never guessing", () => {
  assert.equal(entryLabel(row({}), ME), "Buy-in · you");
  assert.equal(entryLabel(row({ kind: "rebuy", created_by: HOST, entry_source: null }), ME), "Rebuy · host");
  assert.equal(entryLabel(row({ direction: "out", kind: "cashout" }), ME), "Cash-out · you");
  assert.equal(entryLabel(row({ kind: "addon", created_by: HOST }), ME), "Add-on · host");
});

test("parseSelfAmount accepts dollars to cents within the API bounds", () => {
  assert.deepEqual(parseSelfAmount("60"), { ok: true, cents: 6000 });
  assert.deepEqual(parseSelfAmount("$1,234.5"), { ok: true, cents: 123450 });
  assert.deepEqual(parseSelfAmount("0.01"), { ok: true, cents: 1 });
  assert.deepEqual(parseSelfAmount("100000"), { ok: true, cents: MAX_ENTRY_CENTS });
});

test("parseSelfAmount refuses what the API would refuse", () => {
  for (const bad of ["", "abc", "0", "0.00", "-5", "1.234", "100000.01"]) {
    const r = parseSelfAmount(bad);
    assert.equal(r.ok, false, bad);
  }
});
