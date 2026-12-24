-- 0015_m15_live_session_realtime.sql — #15, live session updates.
--
-- Publishes the four tables a live session writes to the supabase_realtime
-- publication, so the session page (components/games/extras/LiveSync.tsx)
-- can hear changes over Supabase Realtime from the browser. That is the
-- whole migration: no policy, column, function or replica-identity change.
--
--   game_sessions        settle / reopen          (UPDATE)
--   session_players      a player seated / left   (INSERT, UPDATE)
--   session_entries      buy-in, cash-out, void   (INSERT, UPDATE)
--   session_settlements  transfers, mark paid     (INSERT, UPDATE)
--
-- ## Who receives what
--
-- postgres_changes evaluates each table's SELECT policy against every
-- subscriber's JWT for every change (the 0003 precedent for profiles). The
-- 0010 policies are member-SELECT-only and `to authenticated`, so a
-- non-member, an ex-member from the moment `left_at` is set, or an anonymous
-- socket receives nothing. RLS stays exactly as 0010 left it.
--
-- ## Replica identity: left at DEFAULT (primary key), deliberately
--
-- REPLICA IDENTITY FULL is NOT set. It would write the whole old row into
-- the WAL for every UPDATE and DELETE. Realtime cannot apply RLS to a DELETE
-- (the row no longer exists to check) and cannot filter DELETE events, so a
-- DELETE goes to every subscriber of the table. Supabase documents that it
-- trims the old record to the primary key when RLS is on, but under FULL
-- that trimming would be the only thing between other groups' deleted rows
-- (amounts, player ids) and every subscriber. Under DEFAULT the old values
-- are never in the change record at all: a DELETE carries only the
-- bigint/uuid primary key — no money, no names. Nothing here needs old
-- values either. The client does not listen
-- to DELETE at all: the one delete a session sees (reopen clears its
-- settlements) happens in the same transaction as an UPDATE of the
-- game_sessions row, and that UPDATE is what the page hears. INSERT and
-- UPDATE events carry the new row in full under DEFAULT, which is all the
-- `session_id=eq.<id>` / `id=eq.<id>` filters need. The page never renders
-- an event body anyway — every event triggers a refetch through the normal
-- RLS-scoped reads.
--
-- ## Idempotent, and a NOTICE (not a failure) without the publication
--
-- Each table is added only if pg_publication_tables does not already list
-- it, so re-running is a no-op. Supabase creates and owns supabase_realtime
-- in every project, production included. If it is absent this is not a
-- Supabase database (a plain Postgres used to check migrations), and the
-- right move is to skip with a notice: creating the publication here would
-- invent Supabase-managed infrastructure, and failing would block an
-- unrelated migration chain over a feature whose absence is harmless — the
-- page hides its "Live" indicator and works on manual refresh, exactly as
-- before. A publication declared FOR ALL TABLES already covers these tables
-- and cannot be altered table by table, so it is skipped too. Verify in
-- production with the read-only check at the bottom.
--
-- Independent of 0011–0014 and 0016+ (touches only 0010's tables), and does
-- not depend on 0009. Runs in its own transaction.

do $$
declare
  t text;
  pub_all boolean;
begin
  select puballtables into pub_all
  from pg_publication where pubname = 'supabase_realtime';

  if not found then
    raise notice '0015: publication supabase_realtime does not exist — not a Supabase database; skipping (live session sync stays off)';
    return;
  end if;

  if pub_all then
    raise notice '0015: supabase_realtime is FOR ALL TABLES — session tables already published; nothing to do';
    return;
  end if;

  foreach t in array array[
    'game_sessions', 'session_players', 'session_entries', 'session_settlements'
  ] loop
    if exists (
      select 1 from pg_publication_tables
      where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = t
    ) then
      raise notice '0015: public.% already in supabase_realtime', t;
    else
      execute format('alter publication supabase_realtime add table public.%I', t);
      raise notice '0015: added public.% to supabase_realtime', t;
    end if;
  end loop;
end
$$;

-- Read-only verification (run after applying; expect four rows, and
-- relreplident = 'd' for each — DEFAULT, not 'f' FULL):
--
--   select pt.tablename, c.relreplident
--   from pg_publication_tables pt
--   join pg_class c on c.oid = format('%I.%I', pt.schemaname, pt.tablename)::regclass
--   where pt.pubname = 'supabase_realtime' and pt.schemaname = 'public'
--     and pt.tablename in ('game_sessions', 'session_players',
--                          'session_entries', 'session_settlements')
--   order by 1;
