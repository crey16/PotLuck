import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  PAYOUT_MODES,
  bpToPercentLabel,
  buildFinishInput,
  ordinal,
  parsePercentToBp,
  parseStructureValues,
  payoutErrorMessage,
  suggestedPercents,
  totalBp,
  type TournamentPayoutRecord,
  type TournamentRecord,
  type TournamentSummary,
} from "./tournaments";
import { GamesApiError } from "./api";
import {
  EntrantsPanel,
  PayoutList,
  TournamentBoardTable,
  TournamentList,
  type EntrantsPanelProps,
} from "@/components/games/tournaments/TournamentViews";
import { FinishPanel } from "@/components/games/tournaments/FinishPanel";
import { TournamentsLink } from "@/components/games/extras/TournamentsLink";

/**
 * Tournaments (#13). The money is computed in api/games_tournaments.py and
 * pinned in api/test_games_tournaments.py; these tests pin the parsing the
 * client does before it asks, and what the pages SHOW — where a tournament
 * feature goes wrong quietly: a percentage that parses a cent off, a
 * results board that looks like the cash board, a finish form offered to
 * someone the API will refuse.
 */

const NAMES = new Map([
  ["p1", "Ann"],
  ["p2", "Ben"],
  ["p3", "Cat"],
]);

function tournament(over: Partial<TournamentRecord> = {}): TournamentRecord {
  return {
    id: "t1",
    group_id: "g1",
    tournament_date: "2026-12-05",
    name: "Friday freezeout",
    currency: "USD",
    buyin_cents: 2000,
    addon_cents: 1000,
    status: "open",
    payout_mode: null,
    finished_at: null,
    created_at: "2026-12-05T20:00:00Z",
    ...over,
  };
}

function summary(over: Partial<TournamentSummary> = {}): TournamentSummary {
  return {
    status: "open",
    prize_pool_cents: 9000,
    entries: 4,
    entrants: [
      { player_id: "p1", reentries: 0, addons: 1, finish_place: null, entries: 1, paid_in_cents: 3000, won_cents: null, profit_cents: null },
      { player_id: "p2", reentries: 1, addons: 0, finish_place: null, entries: 2, paid_in_cents: 4000, won_cents: null, profit_cents: null },
      { player_id: "p3", reentries: 0, addons: 0, finish_place: null, entries: 1, paid_in_cents: 2000, won_cents: null, profit_cents: null },
    ],
    ...over,
  };
}

/* ---------------------------------------------------------------- model */

test("payout modes are pinned (mirrored by the Python test)", () => {
  assert.deepEqual([...PAYOUT_MODES], ["percent", "amount"]);
});

test("percentages parse to exact basis points, by string", () => {
  assert.equal(parsePercentToBp("50"), 5000);
  assert.equal(parsePercentToBp("33.33"), 3333);
  assert.equal(parsePercentToBp("12.5%"), 1250);
  assert.equal(parsePercentToBp(" 0.01 "), 1);
  assert.equal(parsePercentToBp("100"), 10000);
  for (const bad of ["", "0", "100.01", "101", "33.333", "-5", "abc", "1e2"]) {
    assert.equal(parsePercentToBp(bad), null, bad);
  }
});

test("basis points format back without float noise", () => {
  assert.equal(bpToPercentLabel(5000), "50%");
  assert.equal(bpToPercentLabel(3333), "33.33%");
  assert.equal(bpToPercentLabel(1250), "12.5%");
  assert.equal(bpToPercentLabel(5), "0.05%");
  for (const bp of [1, 99, 1250, 3333, 10000]) {
    assert.equal(parsePercentToBp(bpToPercentLabel(bp)), bp);
  }
});

test("ordinals", () => {
  assert.deepEqual([1, 2, 3, 4, 11, 12, 13, 21, 22, 23].map(ordinal), [
    "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd",
  ]);
});

test("suggested structures total 100% and never pay more places than players", () => {
  for (let n = 2; n <= 60; n++) {
    const s = suggestedPercents(n);
    assert.equal(totalBp(s), 10000, `n=${n}`);
    assert.ok(s.length <= n, `n=${n}`);
    assert.deepEqual(s, [...s].sort((a, b) => b - a), `n=${n}`);
  }
});

test("structure values parse per mode; amounts are cents by string", () => {
  assert.deepEqual(parseStructureValues("percent", [{ value: "65" }, { value: "35" }]), {
    ok: true,
    values: [6500, 3500],
  });
  assert.deepEqual(parseStructureValues("amount", [{ value: "60" }, { value: "19.99" }]), {
    ok: true,
    values: [6000, 1999],
  });
  const bad = parseStructureValues("percent", [{ value: "65" }, { value: "x" }]);
  assert.equal(bad.ok, false);
  assert.match(!bad.ok ? bad.error : "", /2nd/);
  assert.equal(parseStructureValues("amount", []).ok, false);
});

test("finish input pairs each paid place with a distinct finisher", () => {
  assert.deepEqual(
    buildFinishInput("percent", [
      { value: "70", playerId: "p2" },
      { value: "30", playerId: "p1" },
    ]),
    {
      ok: true,
      values: [7000, 3000],
      places: [
        { player_id: "p2", place: 1 },
        { player_id: "p1", place: 2 },
      ],
    }
  );
  const missing = buildFinishInput("percent", [{ value: "100", playerId: "" }]);
  assert.equal(missing.ok, false);
  const twice = buildFinishInput("amount", [
    { value: "50", playerId: "p1" },
    { value: "40", playerId: "p1" },
  ]);
  assert.equal(twice.ok, false);
  assert.match(!twice.ok ? twice.error : "", /two places/);
});

test("API error codes become plain copy, and a mismatch says what must match", () => {
  const e = new GamesApiError("x", 422, { error: "payout_mismatch", pool_cents: 9000, payout_total_cents: 8000 });
  assert.match(payoutErrorMessage(e), /prize pool exactly/);
  assert.match(payoutErrorMessage(new GamesApiError("x", 422, { error: "tie" })), /chop/);
  assert.equal(payoutErrorMessage(new GamesApiError("plain", 403)), "plain");
});

/* ---------------------------------------------------------------- render */

const isBlueprint = (markup: string) => {
  assert.match(markup, /class="blueprint[ "]/);
  assert.doesNotMatch(markup, /class="card[ "]/);
};

test("the group page link goes to the group's tournaments, as a blueprint panel", () => {
  const markup = renderToStaticMarkup(h(TournamentsLink, { groupId: "g1" }));
  assert.match(markup, /href="\/games\/g1\/tournaments"/);
  isBlueprint(markup);
});

test("the list shows field size, buy-in and the winner of a finished night", () => {
  const markup = renderToStaticMarkup(
    h(TournamentList, {
      groupId: "g1",
      tournaments: [tournament(), tournament({ id: "t2", status: "finished", name: null })],
      fieldSize: new Map([["t1", 3], ["t2", 5]]),
      winners: new Map([["t2", "Ben"]]),
    })
  );
  isBlueprint(markup);
  assert.match(markup, /href="\/games\/g1\/tournaments\/t2"/);
  assert.match(markup, /3 players/);
  assert.match(markup, /\$20\.00 buy-in · \$10\.00 add-on/);
  assert.match(markup, /1st Ben/);
  assert.match(markup, /OPEN/);
  assert.match(markup, /Tournament 2026-12-05/); // unnamed night
});

test("an empty list says so", () => {
  const markup = renderToStaticMarkup(
    h(TournamentList, { groupId: "g1", tournaments: [], fieldSize: new Map(), winners: new Map() })
  );
  assert.match(markup, /No tournaments yet/);
});

test("the results board is labelled as tournament-only and never as the cash board", () => {
  const markup = renderToStaticMarkup(
    h(TournamentBoardTable, {
      board: {
        tournaments: 2,
        rows: [
          { player_id: "p2", tournaments: 2, itm: 2, wins: 1, best_finish: 1, paid_in_cents: 6000, won_cents: 9000, profit_cents: 3000 },
          { player_id: "p3", tournaments: 1, itm: 0, wins: 0, best_finish: null, paid_in_cents: 2000, won_cents: 0, profit_cents: -2000 },
        ],
      },
      playerNames: NAMES,
    })
  );
  isBlueprint(markup);
  assert.match(markup, /Tournament results only/);
  assert.match(markup, /never\s+mixed in/);
  assert.match(markup, /2 played · 2 ITM · 1 win · best 1st/);
  assert.match(markup, /\+\$30\.00/);
  assert.match(markup, /-\$20\.00/);
  assert.doesNotMatch(markup, /best null/);
});

test("an empty results board explains when it fills in", () => {
  const markup = renderToStaticMarkup(
    h(TournamentBoardTable, { board: { tournaments: 0, rows: [] }, playerNames: NAMES })
  );
  assert.match(markup, /once a tournament is finished/);
});

function entrantsProps(over: Partial<EntrantsPanelProps> = {}): EntrantsPanelProps {
  return {
    tournament: tournament(),
    summary: summary(),
    playerNames: NAMES,
    canRemove: false,
    busy: false,
    onCounts: () => {},
    onRemove: () => {},
    ...over,
  };
}

test("an open field offers re-entries and add-ons, with the server's paid-in", () => {
  const markup = renderToStaticMarkup(h(EntrantsPanel, entrantsProps()));
  isBlueprint(markup);
  assert.match(markup, /2 bullets · in \$40\.00/);
  assert.match(markup, /1 bullet · 1 add-on · in \$30\.00/);
  assert.match(markup, /\+ Re-entry/);
  assert.match(markup, /\+ Add-on/);
  // Undo appears only where there is something to undo.
  assert.equal((markup.match(/− Re-entry/g) ?? []).length, 1);
  assert.doesNotMatch(markup, />Remove</); // members cannot remove
});

test("no add-on button when the tournament has no add-on; managers may remove", () => {
  const markup = renderToStaticMarkup(
    h(EntrantsPanel, entrantsProps({ tournament: tournament({ addon_cents: null }), canRemove: true }))
  );
  assert.doesNotMatch(markup, /Add-on/);
  assert.match(markup, />Remove</);
});

test("a finished field shows places and profit and offers no edits", () => {
  const markup = renderToStaticMarkup(
    h(
      EntrantsPanel,
      entrantsProps({
        tournament: tournament({ status: "finished" }),
        summary: summary({
          status: "finished",
          entrants: [
            { player_id: "p2", reentries: 1, addons: 0, finish_place: 1, entries: 2, paid_in_cents: 4000, won_cents: 6300, profit_cents: 2300 },
            { player_id: "p3", reentries: 0, addons: 0, finish_place: 2, entries: 1, paid_in_cents: 2000, won_cents: 2700, profit_cents: 700 },
            { player_id: "p1", reentries: 0, addons: 1, finish_place: null, entries: 1, paid_in_cents: 3000, won_cents: 0, profit_cents: -3000 },
          ],
        }),
        canRemove: true,
      })
    )
  );
  assert.match(markup, /1st<\/span>Ben/);
  assert.match(markup, /\+\$23\.00/);
  assert.match(markup, /-\$30\.00/);
  assert.doesNotMatch(markup, /Re-entry|>Remove</);
});

test("payouts are owed by the bank, with the share as entered and a paid box", () => {
  const payouts: TournamentPayoutRecord[] = [
    { id: 1, tournament_id: "t1", place: 1, player_id: "p2", amount_cents: 6300, share_bp: 7000, paid_at: "2026-12-06T01:00:00Z" },
    { id: 2, tournament_id: "t1", place: 2, player_id: "p3", amount_cents: 2700, share_bp: 3000, paid_at: null },
  ];
  const markup = renderToStaticMarkup(
    h(PayoutList, { payouts, playerNames: NAMES, busy: false, onTogglePaid: () => {} })
  );
  isBlueprint(markup);
  assert.match(markup, /prize pool/);
  assert.match(markup, /Nobody owes anyone else/);
  assert.match(markup, /70% of the pool/);
  assert.match(markup, /\$63\.00/);
  assert.match(markup, /1 to pay/);
  assert.equal((markup.match(/type="checkbox"/g) ?? []).length, 2);
  assert.equal((markup.match(/checked=""/g) ?? []).length, 1);
});

test("the finish form starts from a structure for the field size and shows the pool", () => {
  const markup = renderToStaticMarkup(
    h(FinishPanel, {
      tournamentId: "t1",
      summary: summary(),
      playerNames: NAMES,
      busy: false,
      onFinish: async () => true,
    })
  );
  isBlueprint(markup);
  assert.match(markup, /pool \$90\.00/);
  // Three players → winner takes all by default.
  assert.match(markup, /value="100"/);
  assert.match(markup, /Who finished 1st\?/);
  assert.match(markup, /total 100%/);
  assert.match(markup, /chop is entered as\s+fixed amounts/);
  assert.match(markup, /Preview payouts/);
  // No amount is shown until the API has computed one.
  assert.doesNotMatch(markup, /tourn-place-amount/);
});
