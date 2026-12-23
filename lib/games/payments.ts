// Payment handles and tap-to-pay links for the settle-up list (M15 extra,
// issue #11).
//
// Pure functions first, then the one client write wrapper. The URL builder
// is the part that can hurt someone: a handle is interpolated into a link
// that opens a payment app, so every handle is re-validated here against
// the same strict ASCII patterns the API and migration 0011 enforce (keep
// all three identical), every interpolated piece is percent-encoded, and a
// link that cannot be built correctly is not built at all.
//
// MONEY IS NEVER RECOMPUTED HERE. The amount is the stored settlement row's
// `amount_cents`, produced by api/games.py at settle time, rendered to a
// decimal string by `formatCents` (lib/games/money.ts) — the one place
// dollars-as-text exists — with its "$" and digit grouping removed.
//
// Link formats, and how sure we are of each (checked 2026-12-20):
//   Venmo    https://venmo.com/?txn=pay&recipients=<u>&amount=<d>&note=<m>
//            txn/recipients/amount/note are Venmo's own payment-link
//            parameters (their payment-links docs; amount was long
//            undocumented but widely used). USD only. Universal link: opens
//            the app on a phone, the web on a desktop.
//   Cash App https://cash.app/$<cashtag>/<d>
//            amount-in-path has worked since 2015 (Square announcement);
//            Cash App does NOT support a prefilled note. USD only.
//   PayPal   https://paypal.me/<name>/<d><CUR>
//            amount + ISO currency suffix are documented in PayPal's
//            PayPal.Me FAQ; whether a decimal amount is honoured is not
//            stated there. No prefilled note.
// None of the three has been exercised on a device by this change.

import { formatCents } from "./money";

export const PAYMENT_PROVIDERS = ["venmo", "cashapp", "paypal"] as const;
export type PaymentProvider = (typeof PAYMENT_PROVIDERS)[number];

export const PROVIDER_LABEL: Record<PaymentProvider, string> = {
  venmo: "Venmo",
  cashapp: "Cash App",
  paypal: "PayPal",
};

/** What the player types before the name, shown as an input prefix. */
export const PROVIDER_SIGIL: Record<PaymentProvider, string> = {
  venmo: "@",
  cashapp: "$",
  paypal: "paypal.me/",
};

export const PROVIDER_RULE: Record<PaymentProvider, string> = {
  venmo: "5–30 letters, numbers, hyphens or underscores",
  cashapp: "up to 20 letters, numbers or underscores, with at least one letter",
  paypal: "up to 20 letters and numbers",
};

// Explicit ASCII classes, anchored — never \w. Mirrors api/games_payments.py.
const PATTERN: Record<PaymentProvider, RegExp> = {
  venmo: /^[A-Za-z0-9_-]{5,30}$/,
  cashapp: /^(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{1,20}$/,
  paypal: /^[A-Za-z0-9]{1,20}$/,
};

const STRIP_SIGIL: Record<PaymentProvider, string> = {
  venmo: "@",
  cashapp: "$",
  paypal: "",
};

/** Venmo and Cash App move US dollars only; PayPal takes a currency code. */
const USD_ONLY: Record<PaymentProvider, boolean> = {
  venmo: true,
  cashapp: true,
  paypal: false,
};

export function isPaymentProvider(value: unknown): value is PaymentProvider {
  return (
    typeof value === "string" &&
    (PAYMENT_PROVIDERS as readonly string[]).includes(value)
  );
}

/**
 * The stored form of a handle, or null if it is not valid for the provider.
 * Trims whitespace and one leading sigil (@name, $Cashtag); everything else
 * must already match. Same rules as the API's `normalize_handle`.
 */
export function normalizeHandle(
  provider: PaymentProvider,
  raw: string
): string | null {
  let value = raw.trim();
  const sigil = STRIP_SIGIL[provider];
  if (sigil && value.startsWith(sigil)) value = value.slice(sigil.length);
  return PATTERN[provider].test(value) ? value : null;
}

/**
 * A positive integer cent amount as the plain decimal a payment URL wants:
 * 4000 → "40.00", 1234567 → "12345.67". Formatting only — derived from
 * formatCents, never from float arithmetic. Null for anything that is not a
 * positive safe integer (a transfer is always > 0 by schema).
 */
export function centsToAmountString(cents: number): string | null {
  if (!Number.isSafeInteger(cents) || cents <= 0) return null;
  return formatCents(cents).replace(/[$,]/g, "");
}

const MEMO_GROUP_MAX = 40;

/**
 * "PotLuck <group> <date>" — what the payee sees in their Venmo feed.
 * Control characters are dropped and whitespace collapsed so a group name
 * can never inject a line break or an over-long note.
 */
export function paymentMemo(groupName: string, sessionDate: string): string {
  const clean = (s: string) => s.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim();
  let group = clean(groupName);
  if (group.length > MEMO_GROUP_MAX) group = `${group.slice(0, MEMO_GROUP_MAX - 1).trimEnd()}…`;
  const date = /^\d{4}-\d{2}-\d{2}$/.test(sessionDate) ? sessionDate : "";
  return ["PotLuck", group, date].filter(Boolean).join(" ");
}

export interface PaymentLinkInput {
  provider: PaymentProvider;
  handle: string;
  amountCents: number;
  currency: string;
  memo: string;
}

export interface PaymentLink {
  provider: PaymentProvider;
  label: string;
  href: string;
  /** False when the provider cannot carry the memo (Cash App, PayPal). */
  carriesMemo: boolean;
}

/**
 * The tap-to-pay URL for one transfer, or null when one cannot be built
 * honestly: an invalid handle, a non-positive amount, or a currency the
 * provider does not move. A missing link is always better than a link that
 * prefills the wrong amount or the wrong recipient.
 */
export function buildPaymentLink(input: PaymentLinkInput): PaymentLink | null {
  const { provider } = input;
  if (!isPaymentProvider(provider)) return null;
  const handle = PATTERN[provider].test(input.handle) ? input.handle : null;
  if (handle === null) return null;
  const amount = centsToAmountString(input.amountCents);
  if (amount === null) return null;
  const currency = input.currency.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) return null;
  if (USD_ONLY[provider] && currency !== "USD") return null;

  const label = PROVIDER_LABEL[provider];
  const enc = encodeURIComponent;
  switch (provider) {
    case "venmo":
      return {
        provider,
        label,
        carriesMemo: true,
        href:
          `https://venmo.com/?txn=pay&recipients=${enc(handle)}` +
          `&amount=${enc(amount)}&note=${enc(input.memo)}`,
      };
    case "cashapp":
      return {
        provider,
        label,
        carriesMemo: false,
        href: `https://cash.app/$${enc(handle)}/${enc(amount)}`,
      };
    case "paypal":
      return {
        provider,
        label,
        carriesMemo: false,
        href: `https://paypal.me/${enc(handle)}/${enc(amount)}${currency}`,
      };
  }
}

/** A row of group_player_payment_handles as RLS returns it. */
export interface PaymentHandleRecord {
  player_id: string;
  provider: PaymentProvider;
  handle: string;
}

export type HandleSet = Partial<Record<PaymentProvider, string>>;

/** player id → provider → handle, ignoring any row that is not well formed. */
export function handlesByPlayer(
  rows: PaymentHandleRecord[]
): Map<string, HandleSet> {
  const out = new Map<string, HandleSet>();
  for (const row of rows) {
    if (!isPaymentProvider(row.provider)) continue;
    const set = out.get(row.player_id) ?? {};
    set[row.provider] = row.handle;
    out.set(row.player_id, set);
  }
  return out;
}

/** Every link that can be built for paying `handles`, in provider order. */
export function paymentLinksFor(
  handles: HandleSet | undefined,
  amountCents: number,
  currency: string,
  memo: string
): PaymentLink[] {
  if (!handles) return [];
  const links: PaymentLink[] = [];
  for (const provider of PAYMENT_PROVIDERS) {
    const handle = handles[provider];
    if (!handle) continue;
    const link = buildPaymentLink({ provider, handle, amountCents, currency, memo });
    if (link) links.push(link);
  }
  return links;
}

// ---------------------------------------------------------------------
// Client write — through FastAPI, like every games write.
// ---------------------------------------------------------------------

/**
 * Replace the caller's handle set for their claimed player. Absent or empty
 * providers are cleared. The API refuses anyone but the claimer.
 */
export async function setPaymentHandles(
  playerId: string,
  handles: HandleSet
): Promise<{ player_id: string; handles: HandleSet }> {
  // Loaded on use so the pure functions above stay importable in tests and
  // keep the SDK off the first-paint path (lib/supabase/lazyClient.ts).
  // ./api is a "use client" module: a static value import from here would
  // trip the server/client boundary guard (components/drill/clientBoundary).
  const [
    { supabaseConfigured },
    { loadSupabaseClient },
    { traceHeaders },
    { GamesApiError },
  ] = await Promise.all([
    import("../supabase/env"),
    import("../supabase/lazyClient"),
    import("../observability/clientTrace"),
    import("./api"),
  ]);
  if (!supabaseConfigured()) throw new GamesApiError("Supabase is not configured.");
  const supabase = await loadSupabaseClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session) throw new GamesApiError("Your session expired. Sign in again.", 401);
  const body: Record<PaymentProvider, string | null> = {
    venmo: handles.venmo ?? null,
    cashapp: handles.cashapp ?? null,
    paypal: handles.paypal ?? null,
  };
  const response = await fetch(
    `/api/games/players/${encodeURIComponent(playerId)}/payment-handles`,
    {
      method: "PUT",
      headers: {
        Authorization: `Bearer ${session.access_token}`,
        "Content-Type": "application/json",
        ...traceHeaders(),
      },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    let detail: unknown;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      detail = parsed.detail;
      if (typeof parsed.detail === "string") message = parsed.detail;
    } catch {
      // The status is still useful when the response is not JSON.
    }
    throw new GamesApiError(message, response.status, detail);
  }
  return (await response.json()) as { player_id: string; handles: HandleSet };
}
