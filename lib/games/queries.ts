// Every direct Supabase read for the home-game tracker goes through this
// barrel and nowhere else, mirroring lib/social/queries.ts. RLS (migration
// 0010) does the scoping: a non-member — or an ex-member — simply gets
// empty results, and the pages treat empty as not-found rather than
// confirming existence.
//
// Since the foundation issue (#2) the reads live in lib/games/queries/, one
// module per feature, so parallel feature issues each own a file instead of
// all editing this one. Import from "@/lib/games/queries" as before.

export * from "./queries/core";
export * from "./queries/payments";
export * from "./queries/disputes";
export * from "./queries/tournaments";
export * from "./queries/selfentry";
export * from "./queries/live";
