-- 0012_m15_disputes.sql — disputes on home-game ledger entries (#12).
--
-- A group member flags a session entry as wrong with a short reason; a
-- group manager rules on it (upheld / rejected), or the member who raised
-- it withdraws it. Depends only on 0001 (profiles) and 0010 (the games
-- tables); independent of every other reserved migration and of 0009.
--
-- Load-bearing properties:
--
-- 1. THE LEDGER IS NEVER EDITED BY A DISPUTE. Nothing here alters
--    session_entries. If an entry really is wrong it is corrected through
--    the existing void / re-enter flow (api/games.py), and an upheld ruling
--    LINKS to the replacement entry.
-- 2. APPEND-ONLY HISTORY. A dispute row is never updated; its ruling is a
--    second row, at most one per dispute. "Open" is derived (no ruling
--    row), never stored. Triggers refuse UPDATE always and DELETE unless it
--    arrives as a cascade (the documented manual cleanup deletes
--    game_sessions rows, which must still work).
-- 3. CLOSED-WRITE RLS, exactly like 0010: active members SELECT, nobody
--    writes except the FastAPI service connection (api/games_disputes.py).
-- 4. STRICT SEPARATION FROM TRAINING DATA: nothing references attempts,
--    skill_stats, play_* or XP.
--
-- Idempotent: safe to re-run after a partial apply.

create table if not exists public.entry_disputes (
  id          bigint generated always as identity primary key,
  entry_id    bigint not null references public.session_entries(id) on delete cascade,
  -- Denormalised from the entry so RLS and the session view need no join;
  -- the trigger below guarantees it always equals the entry's session.
  session_id  uuid not null references public.game_sessions(id) on delete cascade,
  raised_by   uuid not null references public.profiles(id),
  reason      text not null check (length(reason) between 3 and 280),
  created_at  timestamptz not null default now()
);

create index if not exists entry_disputes_by_session
  on public.entry_disputes (session_id, created_at);
create index if not exists entry_disputes_by_entry
  on public.entry_disputes (entry_id, raised_by);

create table if not exists public.entry_dispute_resolutions (
  id                    bigint generated always as identity primary key,
  dispute_id            bigint not null unique
                          references public.entry_disputes(id) on delete cascade,
  outcome               text not null check (outcome in ('upheld', 'rejected', 'withdrawn')),
  note                  text check (note is null or length(note) <= 280),
  -- The corrected entry an upheld ruling points at (void + re-enter).
  replacement_entry_id  bigint references public.session_entries(id) on delete cascade,
  resolved_by           uuid not null references public.profiles(id),
  resolved_at           timestamptz not null default now(),
  check (replacement_entry_id is null or outcome = 'upheld')
);

-- ---------------------------------------------------------------------
-- Integrity triggers
-- ---------------------------------------------------------------------

create or replace function public.entry_dispute_session_matches()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  if new.session_id is distinct from
     (select session_id from session_entries where id = new.entry_id) then
    raise exception 'entry_disputes.session_id must be the entry''s session';
  end if;
  return new;
end;
$$;

drop trigger if exists entry_disputes_session_matches on public.entry_disputes;
create trigger entry_disputes_session_matches
  before insert on public.entry_disputes
  for each row execute function public.entry_dispute_session_matches();

-- UPDATE is always refused. DELETE is refused unless it is a cascade from a
-- parent row (pg_trigger_depth() > 1 inside the RI cascade), so history
-- cannot be erased row by row, but deleting a whole session still works.
create or replace function public.entry_disputes_append_only()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  if tg_op = 'UPDATE' or pg_trigger_depth() <= 1 then
    raise exception '% is append-only (% refused)', tg_table_name, tg_op;
  end if;
  return old;
end;
$$;

drop trigger if exists entry_disputes_append_only on public.entry_disputes;
create trigger entry_disputes_append_only
  before update or delete on public.entry_disputes
  for each row execute function public.entry_disputes_append_only();

drop trigger if exists entry_dispute_resolutions_append_only
  on public.entry_dispute_resolutions;
create trigger entry_dispute_resolutions_append_only
  before update or delete on public.entry_dispute_resolutions
  for each row execute function public.entry_disputes_append_only();

-- ---------------------------------------------------------------------
-- RLS — member-only SELECT, no write policies at all
-- ---------------------------------------------------------------------

alter table public.entry_disputes            enable row level security;
alter table public.entry_dispute_resolutions enable row level security;

-- Supabase's default privileges grant anon/authenticated everything and
-- leave RLS to say no. Narrow the grants too (as 0004 does), so a future
-- policy typo cannot open a write path: authenticated may only SELECT.
revoke all on table public.entry_disputes            from anon, authenticated;
revoke all on table public.entry_dispute_resolutions from anon, authenticated;
grant select on table public.entry_disputes            to authenticated;
grant select on table public.entry_dispute_resolutions to authenticated;

drop policy if exists "members read disputes" on public.entry_disputes;
create policy "members read disputes" on public.entry_disputes
  for select to authenticated
  using (public.is_active_group_member(
    (select group_id from public.game_sessions gs where gs.id = session_id)
  ));

drop policy if exists "members read dispute rulings" on public.entry_dispute_resolutions;
create policy "members read dispute rulings" on public.entry_dispute_resolutions
  for select to authenticated
  using (public.is_active_group_member(
    (select gs.group_id
       from public.entry_disputes d
       join public.game_sessions gs on gs.id = d.session_id
      where d.id = dispute_id)
  ));
