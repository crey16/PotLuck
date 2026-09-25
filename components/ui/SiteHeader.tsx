"use client";

import Link from "next/link";
import { Suspense, use, useCallback, useEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { loadSupabaseClient, warmSupabaseClient } from "@/lib/supabase/lazyClient";
import { supabaseConfigured } from "@/lib/supabase/env";
import { THEME_COOKIE, type Theme } from "@/lib/theme";

const NAV = [
  { href: "/", label: "Home" },
  // Learn sits in the top bar, ahead of Drill, because it is the on-ramp: the
  // lessons teach the decision and the drills make it automatic. It used to
  // live in the account dropdown, two clicks deep behind an avatar, which is
  // the wrong place for the thing a new player should reach for first.
  { href: "/learn", label: "Learn" },
  { href: "/drill", label: "Drill" },
  // Play follows Drill because that is the progression: learn the decision,
  // make the math automatic, then apply both against real solver output. It
  // shipped in this bar in M6 and was swept into the account dropdown by the
  // redesign-v2 pass, which was cutting a nine-item nav down to five rather
  // than judging Play unfinished. It is the most substantial training surface
  // in the app and the one M10 builds on; buried behind an avatar it gets no
  // use and therefore generates no feedback about what M10 has to fix.
  { href: "/play", label: "Play" },
  // Games is the home-game tracker (M15) — real cash games, not training. It
  // sits in the top bar rather than the account dropdown for the same reason
  // Play does: it is used live, on a phone, between hands, and a surface that
  // has to be reached through an avatar menu at a poker table gets no use. It
  // follows Play because everything left of it is the training loop and
  // everything right of it is reference material.
  { href: "/games", label: "Games" },
  { href: "/ranges", label: "Ranges" },
  { href: "/reference", label: "Reference" },
  // `/system` is deliberately absent. It is the design-system reference —
  // colour ramps, type scale, component states — which is developer
  // documentation, not something a player has any reason to open. The route
  // stays live and reachable by URL; it just does not spend a nav slot that
  // the player-facing on-ramp needs.
] as const;

const ACCOUNT_NAV = [
  { href: "/friends", label: "Friends" },
  { href: "/leaderboard", label: "Ranks" },
] as const;

/** What the header renders once the profile row arrives. */
export interface HeaderIdentity {
  username: string;
  displayName?: string;
  level?: number;
  streak?: number;
}

export interface SiteHeaderProps {
  /**
   * Known WITHOUT a database read — the layout gets it from the verified JWT.
   *
   * This is the whole reason the profile query could finally be deferred.
   * M8.8C looked at the same idea and correctly rejected it, because back then
   * "signed in" and "we have the username" were the same fact, so deferring
   * meant rendering the signed-out header and swapping it. They are now two
   * facts with two different costs: identity is local JWT verification, and
   * the display values are a round trip. The header commits to the signed-in
   * layout immediately and fills in the text when it lands.
   */
  signedIn: boolean;
  /**
   * The profile row, still in flight. A promise rather than a value so the
   * layout does not await it — awaiting is what put 78ms p50 / 139ms p95 in
   * front of the shell on EVERY route, including the ones that read nothing
   * else (M8.8A §5.4).
   */
  identity?: Promise<HeaderIdentity | null>;
}

function writeThemeCookie(theme: Theme) {
  try {
    document.cookie = `${THEME_COOKIE}=${theme}; path=/; max-age=31536000; samesite=lax`;
  } catch {
    /* cookies blocked — the toggle still works for this page view */
  }
}

/**
 * The identity text, once the row lands. Suspends on `use()` until then.
 *
 * Split into its own component because a `use()` in `SiteHeader` itself would
 * suspend the entire header — the nav, the theme toggle, everything — which is
 * exactly the blocking this change exists to remove. The boundary has to sit
 * around the smallest subtree that genuinely needs the data.
 */
export function AccountName({ identity }: { identity: Promise<HeaderIdentity | null> }) {
  const profile = use(identity);
  if (!profile) return null;
  return (
    <>
      <span
        style={{
          width: 26, height: 26, borderRadius: 999, display: "grid", placeItems: "center",
          background: "var(--color-accent)", color: "#fff",
          fontFamily: "var(--font-heading)", fontWeight: 600, fontSize: 13,
          textTransform: "uppercase",
        }}
      >
        {profile.username.slice(0, 1)}
      </span>
      <span className="site-account-name">{profile.username}</span>
    </>
  );
}

/**
 * Same size and shape as `AccountName`, so nothing moves when it swaps in.
 *
 * Layout stability is a budget, not a nicety — B-CLS in
 * `docs/17-m88a-performance-baseline.md` holds this app to CLS ≤ 0.10, and a
 * placeholder of the wrong width would spend that budget on the one element
 * present on every route.
 */
export function AccountNameFallback() {
  return (
    <>
      <span
        aria-hidden="true"
        style={{
          width: 26, height: 26, borderRadius: 999,
          background: "color-mix(in srgb, var(--color-text) 12%, transparent)",
        }}
      />
      <span
        className="site-account-name"
        aria-hidden="true"
        style={{
          width: "7ch", height: "1em", borderRadius: 3,
          background: "color-mix(in srgb, var(--color-text) 12%, transparent)",
        }}
      />
    </>
  );
}

export function AccountMenuDetails({ identity }: { identity: Promise<HeaderIdentity | null> }) {
  const profile = use(identity);
  if (!profile) return null;
  return (
    <>
      <div style={{ fontFamily: "var(--font-heading)", fontWeight: 600, fontSize: 17, lineHeight: 1.1 }}>
        {profile.displayName ?? profile.username}
      </div>
      <div
        style={{
          fontSize: 12, color: "color-mix(in srgb, var(--color-text) 60%, transparent)",
          marginBottom: "var(--space-3)",
        }}
      >
        @{profile.username}
        {profile.level !== undefined ? ` · Level ${profile.level}` : ""}
      </div>
    </>
  );
}

/**
 * The profile link needs the username, so it waits with the rest of the menu
 * rather than rendering a broken `/u/undefined`.
 */
export function AccountProfileLink({
  identity,
  onNavigate,
}: {
  identity: Promise<HeaderIdentity | null>;
  onNavigate: () => void;
}) {
  const profile = use(identity);
  if (!profile) return null;
  return (
    <Link className="menu-item" href={`/u/${profile.username}`} onClick={onNavigate}>
      Profile
    </Link>
  );
}

/** The streak chip. Absent until the row lands, and absent if there is none. */
export function StreakChip({ identity }: { identity: Promise<HeaderIdentity | null> }) {
  const profile = use(identity);
  if (!profile || profile.streak === undefined) return null;
  return (
    <div
      className="site-streak"
      title="Days played in a row"
      style={{
        display: "flex", alignItems: "center", gap: 6,
        fontFamily: "var(--font-mono)", fontSize: 11, letterSpacing: ".06em",
        color: "var(--color-accent-700)",
      }}
    >
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
        <rect x="3" y="4" width="18" height="18" />
        <path d="M8 2v4M16 2v4M3 10h18" />
      </svg>
      <span className="site-streak-label">{profile.streak}-DAY STREAK</span>
      <span className="site-streak-compact" aria-hidden="true">{profile.streak}D</span>
    </div>
  );
}

export function SiteHeader({ signedIn, identity }: SiteHeaderProps) {
  const pathname = usePathname();
  const router = useRouter();
  const [acctOpen, setAcctOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const navRef = useRef<HTMLElement | null>(null);
  // On a phone the nav is a horizontal strip that scrolls; keep the current
  // route's item in view so a player on /reference is not looking at a strip
  // whose highlighted tab is off the right edge. Desktop: no overflow, no-op.
  useEffect(() => {
    const nav = navRef.current;
    if (!nav || nav.scrollWidth <= nav.clientWidth) return;
    const current = nav.querySelector<HTMLElement>('[aria-current="page"]');
    current?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [pathname]);
  // Present whenever the layout is signed in. Narrowed here so the JSX below
  // reads as one condition rather than repeating the guard at four sites.
  const pending = signedIn ? identity : undefined;

  const toggleTheme = useCallback(() => {
    const root = document.documentElement;
    const next: Theme = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    writeThemeCookie(next);
  }, []);

  // Close the account menu on any outside click.
  useEffect(() => {
    if (!acctOpen) return;
    function onPointerDown(e: PointerEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setAcctOpen(false);
      }
    }
    window.addEventListener("pointerdown", onPointerDown);
    return () => window.removeEventListener("pointerdown", onPointerDown);
  }, [acctOpen]);

  // The Supabase SDK is fetched on demand rather than bundled into the root
  // layout — see lib/supabase/lazyClient.ts. This header is on every route and
  // sign-out is the only thing on it that needs the SDK, so a static import
  // here put 64 kB gzipped in front of hydration product-wide.
  const handleSignOut = useCallback(async () => {
    setAcctOpen(false);
    if (supabaseConfigured()) {
      await (await loadSupabaseClient()).auth.signOut();
    }
    router.push("/login");
    router.refresh();
  }, [router]);

  // Opening the account menu is the only route to the sign-out button, so it
  // is the moment the fetch can start without guessing. By the time the
  // pointer travels to the item the chunk is usually already there.
  // Read from state rather than from a `setAcctOpen` updater: an updater must
  // be pure, and React may run it twice.
  const toggleAccountMenu = useCallback(() => {
    if (!acctOpen) warmSupabaseClient();
    setAcctOpen(!acctOpen);
  }, [acctOpen]);

  const isCurrent = (href: string) =>
    href === "/" ? pathname === "/" : pathname.startsWith(href);

  return (
    <header className="site-header">
      <div className="inner">
        <div className="site-brand" style={{ display: "flex", alignItems: "baseline", gap: 8, marginRight: "auto" }}>
          <Link
            href="/"
            style={{
              fontFamily: "var(--font-heading)", fontWeight: 600, fontSize: 19,
              letterSpacing: ".04em", textTransform: "uppercase", color: "var(--color-text)",
            }}
          >
            PotLuck
          </Link>
          <span
            className="site-brand-tagline"
            style={{
              fontFamily: "var(--font-mono)", fontSize: 10, letterSpacing: ".12em",
              textTransform: "uppercase", color: "var(--color-accent-700)",
            }}
          >
            poker math
          </span>
        </div>

        {signedIn && (
          <nav ref={navRef} className="site-nav" aria-label="Primary" style={{ display: "flex", gap: 2 }}>
            {NAV.map((n) => (
              <Link
                key={n.href}
                href={n.href}
                className="nav-btn"
                aria-current={isCurrent(n.href) ? "page" : undefined}
              >
                {n.label}
              </Link>
            ))}
          </nav>
        )}

        <div
          className="site-actions"
          style={{
            display: "flex", alignItems: "center", gap: "var(--space-3)",
            paddingLeft: "var(--space-4)", borderLeft: "1px solid var(--color-divider)",
          }}
        >
          {/* No fallback: the chip is absent for a streak of zero anyway, so
              reserving space for it would be reserving space for something
              that often never arrives. It sits left of the theme toggle, which
              is right-aligned, so its arrival moves nothing after it. */}
          {pending && (
            <Suspense fallback={null}>
              <StreakChip identity={pending} />
            </Suspense>
          )}

          {/* aria-label, not title: `title` is only a last-resort accessible
              name and is invisible on touch. The SVG is decorative. */}
          <button
            className="iconbtn"
            aria-label="Switch between light and dark theme"
            title="Light / dark"
            onClick={toggleTheme}
          >
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
            </svg>
          </button>

          {signedIn && (
            <div style={{ position: "relative" }} ref={menuRef}>
              <button
                className="site-account-trigger"
                onClick={toggleAccountMenu}
                style={{
                  display: "flex", alignItems: "center", gap: 8,
                  border: "1px solid var(--line)", borderRadius: 999, background: "var(--surface)",
                  color: "var(--color-text)", padding: "4px 10px 4px 4px", cursor: "pointer",
                  fontFamily: "var(--font-body)", fontSize: 13,
                }}
              >
                <Suspense fallback={<AccountNameFallback />}>
                  {pending ? <AccountName identity={pending} /> : <AccountNameFallback />}
                </Suspense>
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <path d="M6 9l6 6 6-6" />
                </svg>
              </button>

              {acctOpen && (
                <div
                  className="blueprint"
                  style={{
                    position: "absolute", right: 0, top: "calc(100% + 10px)", width: 236,
                    background: "var(--surface)", boxShadow: "var(--lift)",
                    padding: "var(--space-3)", zIndex: 40,
                  }}
                >
                  <div className="mono-label" style={{ marginBottom: 6 }}>Account</div>
                  {pending && (
                    <Suspense fallback={null}>
                      <AccountMenuDetails identity={pending} />
                    </Suspense>
                  )}
                  <div
                    style={{
                      display: "flex", flexDirection: "column", gap: 1,
                      borderTop: "1px solid var(--color-divider)", paddingTop: "var(--space-2)",
                    }}
                  >
                    {ACCOUNT_NAV.map((item) => (
                      <Link
                        key={item.href}
                        className="menu-item"
                        href={item.href}
                        onClick={() => setAcctOpen(false)}
                      >
                        {item.label}
                      </Link>
                    ))}
                    {pending && (
                      <Suspense fallback={null}>
                        <AccountProfileLink
                          identity={pending}
                          onNavigate={() => setAcctOpen(false)}
                        />
                      </Suspense>
                    )}
                    <button className="menu-item danger" onClick={handleSignOut}>
                      Sign out
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
