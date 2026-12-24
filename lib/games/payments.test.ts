// Payment links (#11). The URL builder interpolates user-entered handles
// into links that open payment apps, so these tests are mostly about what
// must NOT come out of it: an injected parameter, a second path segment, a
// recomputed amount, or a link for a currency the provider cannot move.

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  PAYMENT_PROVIDERS,
  buildPaymentLink,
  centsToAmountString,
  handlesByPlayer,
  normalizeHandle,
  paymentLinksFor,
  paymentMemo,
  type PaymentProvider,
} from "./payments";
import {
  HandleEditor,
  PaymentLinksView,
} from "../../components/games/extras/PaymentLinks";
import type { SettlementRecord } from "./types";

/* ------------------------------------------------- vocab pinned to Python */

test("providers match the API and the migration", () => {
  assert.deepEqual([...PAYMENT_PROVIDERS], ["venmo", "cashapp", "paypal"]);
  const py = readFileSync(path.join(process.cwd(), "api/games_payments.py"), "utf8");
  assert.match(py, /PAYMENT_PROVIDERS = \("venmo", "cashapp", "paypal"\)/);
  const sql = readFileSync(
    path.join(process.cwd(), "supabase/migrations/0011_m15_payments.sql"),
    "utf8"
  );
  assert.match(sql, /provider in \('venmo', 'cashapp', 'paypal'\)/);
  // The three charset patterns must be the same in all three places.
  for (const pattern of ["[A-Za-z0-9_-]{5,30}", "[A-Za-z0-9_]{1,20}", "[A-Za-z0-9]{1,20}"]) {
    assert.ok(py.includes(pattern), `python lacks ${pattern}`);
    assert.ok(sql.includes(pattern), `sql lacks ${pattern}`);
  }
});

/* ------------------------------------------------------- normalizeHandle */

const VALID: [PaymentProvider, string, string][] = [
  ["venmo", "Collin-Rey", "Collin-Rey"],
  ["venmo", "@collin_rey", "collin_rey"],
  ["venmo", "  abcde ", "abcde"],
  ["cashapp", "$CollinR", "CollinR"],
  ["cashapp", "c", "c"],
  ["cashapp", "a1_b2", "a1_b2"],
  ["paypal", "CollinRey", "CollinRey"],
];

const INVALID: [PaymentProvider, string][] = [
  ["venmo", "abcd"],
  ["venmo", "a".repeat(31)],
  ["venmo", "collin.rey"],
  ["venmo", "collin?txn=charge"],
  ["venmo", "collin&amount=999"],
  ["venmo", "collin#x"],
  ["venmo", "collin\nrey"],
  ["venmo", "cöllin"],
  ["venmo", "@@collin"],
  ["cashapp", ""],
  ["cashapp", "12345"],
  ["cashapp", "x".repeat(21)],
  ["cashapp", "col-lin"],
  ["cashapp", "collin/999"],
  ["cashapp", "collin%2F999"],
  ["paypal", "collin_rey"],
  ["paypal", "paypal.me/collin"],
  ["paypal", "evil.com"],
  ["paypal", "ｃｏｌｌｉｎ"],
];

test("normalizeHandle accepts what the API accepts", () => {
  for (const [p, raw, want] of VALID) assert.equal(normalizeHandle(p, raw), want, `${p}:${raw}`);
});

test("normalizeHandle rejects what the API rejects", () => {
  for (const [p, raw] of INVALID) assert.equal(normalizeHandle(p, raw), null, `${p}:${raw}`);
});

/* ---------------------------------------------------- amount formatting */

test("centsToAmountString is formatting only, never float math", () => {
  assert.equal(centsToAmountString(4000), "40.00");
  assert.equal(centsToAmountString(5), "0.05");
  assert.equal(centsToAmountString(1999), "19.99");
  assert.equal(centsToAmountString(1234567), "12345.67"); // no grouping comma
  assert.equal(centsToAmountString(0), null);
  assert.equal(centsToAmountString(-500), null);
  assert.equal(centsToAmountString(12.5), null);
  assert.equal(centsToAmountString(Number.NaN), null);
});

/* ------------------------------------------------------------------ memo */

test("paymentMemo names the app, group and date", () => {
  assert.equal(paymentMemo("Home Game", "2026-08-26"), "PotLuck Home Game 2026-08-26");
});

test("paymentMemo strips control characters and caps the group", () => {
  assert.equal(paymentMemo("Home\nGame\t", "2026-08-26"), "PotLuck Home Game 2026-08-26");
  const memo = paymentMemo("x".repeat(100), "2026-08-26");
  assert.ok(memo.length <= "PotLuck ".length + 40 + " 2026-08-26".length);
  assert.ok(memo.includes("…"));
  assert.equal(paymentMemo("G", "not-a-date"), "PotLuck G");
});

/* ---------------------------------------------------------- URL builder */

const base = { amountCents: 4050, currency: "USD", memo: "PotLuck Home Game 2026-08-26" };

test("venmo link carries recipient, amount and encoded memo", () => {
  const link = buildPaymentLink({ ...base, provider: "venmo", handle: "collin-rey" });
  assert.ok(link);
  assert.equal(
    link.href,
    "https://venmo.com/?txn=pay&recipients=collin-rey&amount=40.50&note=PotLuck%20Home%20Game%202026-08-26"
  );
  assert.equal(link.carriesMemo, true);
  const url = new URL(link.href);
  assert.equal(url.searchParams.get("txn"), "pay");
  assert.equal(url.searchParams.get("recipients"), "collin-rey");
  assert.equal(url.searchParams.get("amount"), "40.50");
  assert.equal(url.searchParams.get("note"), base.memo);
});

test("venmo memo with URL-significant characters stays inside the note", () => {
  const memo = paymentMemo("A&B ?txn=charge#x", "2026-08-26");
  const link = buildPaymentLink({ ...base, memo, provider: "venmo", handle: "collin-rey" });
  assert.ok(link);
  const url = new URL(link.href);
  assert.equal(url.searchParams.get("txn"), "pay"); // not overridden
  assert.equal(url.searchParams.getAll("txn").length, 1);
  assert.equal(url.searchParams.get("note"), memo);
  assert.equal(url.hash, "");
});

test("cash app link puts the amount in the path", () => {
  const link = buildPaymentLink({ ...base, provider: "cashapp", handle: "CollinR" });
  assert.ok(link);
  assert.equal(link.href, "https://cash.app/$CollinR/40.50");
  assert.equal(link.carriesMemo, false);
  assert.equal(new URL(link.href).host, "cash.app");
});

test("paypal link appends the currency code", () => {
  const link = buildPaymentLink({ ...base, provider: "paypal", handle: "CollinRey" });
  assert.ok(link);
  assert.equal(link.href, "https://paypal.me/CollinRey/40.50USD");
  const eur = buildPaymentLink({ ...base, currency: "eur", provider: "paypal", handle: "CollinRey" });
  assert.equal(eur?.href, "https://paypal.me/CollinRey/40.50EUR");
});

test("venmo and cash app refuse non-USD sessions rather than mislabel the amount", () => {
  assert.equal(buildPaymentLink({ ...base, currency: "EUR", provider: "venmo", handle: "collin-rey" }), null);
  assert.equal(buildPaymentLink({ ...base, currency: "EUR", provider: "cashapp", handle: "CollinR" }), null);
  assert.equal(buildPaymentLink({ ...base, currency: "US", provider: "paypal", handle: "x" }), null);
  assert.equal(buildPaymentLink({ ...base, currency: "U$D", provider: "paypal", handle: "x" }), null);
});

test("an unvalidated handle never reaches a URL, even if it was stored", () => {
  // The builder re-checks; it does not trust its caller or the database.
  for (const [provider, handle] of INVALID) {
    assert.equal(buildPaymentLink({ ...base, provider, handle }), null, `${provider}:${handle}`);
  }
  // Sigils are stripped on input, not at build time.
  assert.equal(buildPaymentLink({ ...base, provider: "cashapp", handle: "$CollinR" }), null);
  assert.equal(
    buildPaymentLink({ ...base, provider: "zelle" as PaymentProvider, handle: "collin" }),
    null
  );
});

test("a non-positive or fractional amount builds no link", () => {
  for (const amountCents of [0, -100, 10.5]) {
    assert.equal(buildPaymentLink({ ...base, amountCents, provider: "venmo", handle: "collin-rey" }), null);
  }
});

test("every built link is https on the provider's own host", () => {
  const hosts: Record<PaymentProvider, string> = {
    venmo: "venmo.com",
    cashapp: "cash.app",
    paypal: "paypal.me",
  };
  const handles: Record<PaymentProvider, string> = {
    venmo: "collin-rey",
    cashapp: "CollinR",
    paypal: "CollinRey",
  };
  for (const provider of PAYMENT_PROVIDERS) {
    const url = new URL(buildPaymentLink({ ...base, provider, handle: handles[provider] })!.href);
    assert.equal(url.protocol, "https:");
    assert.equal(url.host, hosts[provider]);
    assert.equal(url.username + url.password, "");
  }
});

/* ------------------------------------------------- grouping and fan-out */

test("handlesByPlayer groups rows and drops unknown providers", () => {
  const map = handlesByPlayer([
    { player_id: "p1", provider: "venmo", handle: "collin-rey" },
    { player_id: "p1", provider: "paypal", handle: "CollinRey" },
    { player_id: "p2", provider: "zelle" as PaymentProvider, handle: "x" },
  ]);
  assert.deepEqual(map.get("p1"), { venmo: "collin-rey", paypal: "CollinRey" });
  assert.equal(map.has("p2"), false);
});

test("paymentLinksFor keeps provider order and skips unbuildable ones", () => {
  const links = paymentLinksFor(
    { paypal: "CollinRey", venmo: "collin-rey", cashapp: "12345" },
    4000,
    "USD",
    "m"
  );
  assert.deepEqual(links.map((l) => l.provider), ["venmo", "paypal"]);
  assert.deepEqual(paymentLinksFor(undefined, 4000, "USD", "m"), []);
});

/* ------------------------------------------------------------ rendering */

const settlement = (over: Partial<SettlementRecord>): SettlementRecord => ({
  id: 1,
  session_id: "s",
  from_player_id: "loser",
  to_player_id: "winner",
  amount_cents: 4000,
  mode: "fewest_transfers",
  paid_at: null,
  ...over,
});

const names = new Map([
  ["loser", "Rohit"],
  ["winner", "Sahir"],
  ["other", "Brandon"],
  ["me", "Collin"],
]);

const renderView = (over: Partial<Parameters<typeof PaymentLinksView>[0]> = {}) =>
  renderToStaticMarkup(
    h(PaymentLinksView, {
      settlements: [settlement({})],
      playerNames: names,
      handles: new Map([["winner", { venmo: "sahir-v" }]]),
      memo: "PotLuck Home Game 2026-08-26",
      currency: "USD",
      myPlayerId: null,
      ...over,
    })
  );

test("view renders a venmo link with the stored amount, never a recomputed one", () => {
  const html = renderView();
  assert.match(html, /Rohit → Sahir/);
  assert.match(html, /\$40\.00/);
  assert.ok(html.includes("https://venmo.com/?txn=pay&amp;recipients=sahir-v&amp;amount=40.00"));
  assert.match(html, /rel="noopener noreferrer"/);
  assert.ok(!html.includes('class="card'), ".card is a playing-card face, not a container");
});

test("view renders nothing when no payee has a handle", () => {
  assert.equal(renderView({ handles: new Map() }), "");
});

test("view hides transfers already ticked paid", () => {
  assert.equal(renderView({ settlements: [settlement({ paid_at: "2026-08-27T00:00:00Z" })] }), "");
});

test("the viewer's own payment comes first and reads 'You'", () => {
  const html = renderView({
    settlements: [
      settlement({ id: 1, from_player_id: "other", amount_cents: 1000 }),
      settlement({ id: 2, from_player_id: "me", amount_cents: 2500 }),
    ],
    myPlayerId: "me",
  });
  const mine = html.indexOf("You → Sahir");
  const theirs = html.indexOf("Brandon → Sahir");
  assert.ok(mine >= 0 && theirs > mine, "own payment listed first");
  assert.match(html, /pay-row pay-row-mine/);
});

test("a handle that slipped past validation renders no link at all", () => {
  const html = renderView({ handles: new Map([["winner", { venmo: "x?txn=charge" }]]) });
  assert.equal(html, "");
});

test("editor prompts a payee with no handle and opens itself", () => {
  const html = renderToStaticMarkup(
    h(HandleEditor, { playerId: "me", initial: {}, owedToMe: true, onSaved: () => {} })
  );
  assert.match(html, /Add a payment handle so they can pay you/);
  assert.match(html, /<details[^>]*open/);
  for (const label of ["Venmo", "Cash App", "PayPal"]) assert.ok(html.includes(label));
});

test("editor is collapsed and prefilled once handles exist", () => {
  const html = renderToStaticMarkup(
    h(HandleEditor, {
      playerId: "me",
      initial: { venmo: "collin-rey" },
      owedToMe: true,
      onSaved: () => {},
    })
  );
  assert.match(html, /Your payment handles/);
  assert.doesNotMatch(html, /<details[^>]*open/);
  assert.match(html, /value="collin-rey"/);
});
