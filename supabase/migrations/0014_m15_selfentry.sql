-- 0014_m15_selfentry.sql — player self-entry on live home games (#14).
--
-- A player who has claimed their roster row can record their own buy-ins
-- and cash-outs through api/games_selfentry.py. WHO entered a row is
-- already recorded: session_entries.created_by is NOT NULL since 0010 and
-- every write path fills it. What this adds is WHICH RULE SET authorized
-- the row, as a fact fixed at write time (a later claim change cannot
-- rewrite it):
--
--   'self'   — the player's own entry, via the self-entry endpoint
--   'ledger' — reserved for the shared entry form in api/games.py once it
--              stamps its rows (a follow-up; that path is unchanged here)
--   NULL     — written by a path that does not record its source: every
--              row before 0014, imported sheet totals, and api/games.py
--
-- EXPAND ONLY. The column is nullable and the CHECK admits NULL, because
-- api/games.py's existing insert does not know the column exists — a
-- NOT NULL here would reject every ledger-form entry (the 0009 ordering
-- hazard). No policies, no grants: RLS on session_entries stays
-- member-SELECT-only and the existing "members read entries" policy covers
-- the new column. Independent of 0009 and of 0011-0013/0015. Idempotent.
--
-- Deploy order: apply this BEFORE the self-entry code ships; that endpoint
-- writes the column and 500s without it (nothing else does).

alter table public.session_entries
  add column if not exists entry_source text;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'session_entries_entry_source_check'
      and conrelid = 'public.session_entries'::regclass
  ) then
    alter table public.session_entries
      add constraint session_entries_entry_source_check
      check (entry_source is null or entry_source in ('ledger', 'self'));
  end if;
end
$$;

comment on column public.session_entries.entry_source is
  'Which rule set authorized the row: self (player self-entry, #14), ledger (shared form, reserved), NULL (unrecorded: pre-0014, imports, api/games.py). Who: created_by.';
