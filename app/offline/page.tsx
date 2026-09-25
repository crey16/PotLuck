import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "Offline — PotLuck" };

/**
 * What the service worker shows when the network is gone — M8.10.
 *
 * Static, no reads, no client JS needed: this page is the cached fallback for
 * a navigation that failed, so it may be served with no chunks behind it and
 * has to read correctly as plain HTML. It says the true thing: nothing in
 * PotLuck works offline, because a graded answer, a lesson and a solver hand
 * all come from the server. A page that pretended otherwise would be the
 * dishonest empty state the M15 walkthrough went looking for.
 */
export default function OfflinePage() {
  return (
    <main className="page-narrow offline-page">
      <section className="blueprint" style={{ padding: "var(--space-6)" }}>
        <div className="mono-label accent">No connection</div>
        <h1 style={{ marginTop: "var(--space-2)" }}>PotLuck needs the network.</h1>
        <p className="text-dim">
          Drills, lessons, ranges and solver hands are all served live, and a
          graded answer is written to your history the moment you give it.
          None of that is cached on this device, so there is nothing to show
          until you are back online.
        </p>
        <p>
          {/* A Link renders a plain <a>, which is all this page can rely on
              when it is served from the cache with no chunks behind it. */}
          <Link className="btn btn-primary btn-caps" href="/">
            Try again
          </Link>
        </p>
      </section>
    </main>
  );
}
