import type { MetadataRoute } from "next";

/**
 * The installable app's manifest — M8.10.
 *
 * Served at /manifest.webmanifest by Next's metadata route. It is listed in
 * `lib/supabase/authRules.ts` as a public path: the browser fetches it with
 * no session on the install prompt's behalf, and a 307 to /login is not a
 * manifest.
 *
 * `start_url` is `/` and not `/drill`: `/` is the only route that runs the
 * placement check (see CLAUDE.md, "lesson-first is a routing property"), and
 * an installed app that skipped it would onboard a new player into the
 * drills. The icons are plain PNGs in public/icons — the maskable one bleeds
 * to the edge for launchers that cut their own shape.
 */
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "PotLuck — poker math",
    short_name: "PotLuck",
    description:
      "Learn poker decisions, drill the math, and practise against solver output.",
    id: "/",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#15171a",
    theme_color: "#15171a",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      {
        src: "/icons/icon-512-maskable.png",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
  };
}
