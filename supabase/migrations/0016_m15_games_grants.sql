-- 0016_m15_games_grants.sql — narrow table grants on the home-game tables.
--
-- 0010 (the games tables) and 0011 (payment handles) enabled RLS and wrote
-- only member SELECT policies, but left Supabase's default privileges in
-- place: anon and authenticated hold every table privilege, TRUNCATE
-- included. RLS is what says no to INSERT/UPDATE/DELETE, and it does not
-- apply to TRUNCATE at all. PostgREST exposes no TRUNCATE, so this was not
-- reachable through the Data API, but the ledger's only protection against
-- being emptied was the API surface rather than the table itself.
--
-- This applies the pattern 0004, 0012 and 0013 already use: revoke
-- everything from anon and authenticated, then grant authenticated SELECT
-- back. Nothing in the app needs more:
--
--   * every write goes through FastAPI on the `postgres` connection
--     (api/db.py), which owns these tables and is unaffected by grants to
--     the API roles;
--   * browser reads (lib/games/queries/*) and Realtime postgres_changes
--     (0015) need only SELECT for authenticated, still filtered by the
--     existing member-only policies;
--   * no signed-out surface reads these tables (every policy is
--     `to authenticated`).
--
-- No rows, columns, policies, functions or publications change. service_role
-- grants are left as they are. Idempotent: REVOKE/GRANT are no-ops when
-- already in the target state. Depends on 0010 and 0011 having been applied;
-- independent of 0009 and 0012-0015. To undo:
--   grant all on table <t> to anon, authenticated;

do $$
declare
  t text;
begin
  foreach t in array array[
    'poker_groups', 'group_members', 'group_players', 'game_sessions',
    'session_players', 'session_entries', 'session_settlements',
    'group_player_payment_handles'
  ] loop
    execute format('revoke all on table public.%I from anon, authenticated', t);
    execute format('grant select on table public.%I to authenticated', t);
  end loop;
end
$$;

-- Read-only verification (expect exactly one row per table, each
-- `authenticated | SELECT`, and no anon rows):
--
--   select table_name, grantee, privilege_type
--   from information_schema.role_table_grants
--   where table_schema = 'public' and grantee in ('anon', 'authenticated')
--     and table_name in ('poker_groups', 'group_members', 'group_players',
--       'game_sessions', 'session_players', 'session_entries',
--       'session_settlements', 'group_player_payment_handles')
--   order by 1, 2, 3;
