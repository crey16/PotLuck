"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

/**
 * The installable app's page-side wiring — M8.10. Renders nothing until it
 * has something true to say.
 *
 * Three jobs:
 *
 * 1. **Register `/sw.js`** in production only. In development a worker that
 *    survives across `next dev` restarts serves yesterday's offline page and
 *    turns every "why is this stale" into an hour.
 * 2. **Surface an update, never apply one.** When a new worker is installed
 *    and waiting, a bar offers "Reload". The worker only takes over on that
 *    tap (it posts SKIP_WAITING and reloads on `controllerchange`). A silent
 *    swap mid-hand would drop a `/play` decision the server has not seen yet.
 * 3. **Offer install at a sensible moment.** Chrome's `beforeinstallprompt`
 *    is captured and shown only on `/`, only from the second visit, and never
 *    again for 30 days once dismissed. iOS has no such event and gets no fake
 *    one — a "tap Share, then Add to Home Screen" panel is a M8.10 follow-up
 *    once the phone walkthrough says the standalone shell is right.
 *
 * All state is set from event handlers, never inside the effect body (the
 * project's no-setState-in-useEffect rule).
 */

const DISMISS_KEY = "potluck.install.dismissedAt";
const VISITS_KEY = "potluck.visits";
const DISMISS_FOR_MS = 30 * 24 * 60 * 60 * 1000;

interface BeforeInstallPromptEvent extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

function readNumber(key: string): number {
  try {
    return Number(window.localStorage.getItem(key) ?? 0) || 0;
  } catch {
    return 0;
  }
}

function write(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* private mode, quota — the prompt just shows one more time */
  }
}

export function PwaShell() {
  const pathname = usePathname();
  const [waiting, setWaiting] = useState<ServiceWorker | null>(null);
  const [installEvent, setInstallEvent] = useState<BeforeInstallPromptEvent | null>(null);

  useEffect(() => {
    if (process.env.NODE_ENV !== "production") return;
    if (!("serviceWorker" in navigator)) return;
    let cancelled = false;

    navigator.serviceWorker
      .register("/sw.js")
      .then((reg) => {
        if (cancelled) return;
        // Already waiting from a previous load that never reloaded.
        if (reg.waiting && navigator.serviceWorker.controller) setWaiting(reg.waiting);
        reg.addEventListener("updatefound", () => {
          const incoming = reg.installing;
          if (!incoming) return;
          incoming.addEventListener("statechange", () => {
            // "installed" with an existing controller means an UPDATE; on the
            // very first install there is no controller and nothing to offer.
            if (incoming.state === "installed" && navigator.serviceWorker.controller) {
              setWaiting(incoming);
            }
          });
        });
      })
      .catch(() => {
        /* registration failing is not a product failure */
      });

    const onControllerChange = () => window.location.reload();
    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);
    return () => {
      cancelled = true;
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
    };
  }, []);

  useEffect(() => {
    // Count the visit once per page load; the prompt reads the count.
    write(VISITS_KEY, String(readNumber(VISITS_KEY) + 1));
    const onPrompt = (e: Event) => {
      e.preventDefault();
      const dismissedAt = readNumber(DISMISS_KEY);
      if (dismissedAt && Date.now() - dismissedAt < DISMISS_FOR_MS) return;
      if (readNumber(VISITS_KEY) < 2) return;
      setInstallEvent(e as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onPrompt);
    return () => window.removeEventListener("beforeinstallprompt", onPrompt);
  }, []);

  const showInstall = installEvent !== null && pathname === "/";

  if (!waiting && !showInstall) return null;

  return (
    <div className="pwa-bar" role="status">
      {waiting ? (
        <>
          <span>A new version of PotLuck is ready.</span>
          <button
            type="button"
            className="btn btn-primary btn-caps"
            onClick={() => waiting.postMessage({ type: "SKIP_WAITING" })}
          >
            Reload
          </button>
        </>
      ) : (
        <>
          <span>Add PotLuck to your home screen.</span>
          <button
            type="button"
            className="btn btn-primary btn-caps"
            onClick={async () => {
              const ev = installEvent!;
              setInstallEvent(null);
              await ev.prompt();
              const { outcome } = await ev.userChoice;
              if (outcome === "dismissed") write(DISMISS_KEY, String(Date.now()));
            }}
          >
            Install
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-caps"
            aria-label="Not now"
            onClick={() => {
              setInstallEvent(null);
              write(DISMISS_KEY, String(Date.now()));
            }}
          >
            Not now
          </button>
        </>
      )}
    </div>
  );
}
