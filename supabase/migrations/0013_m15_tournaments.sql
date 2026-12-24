-- 0013_m15_tournaments.sql — home game tournament nights (#13).
--
-- A tournament night in a group: one buy-in price, optional re-entries
-- (each costs the buy-in again) and an optional fixed-price add-on,
-- finishing places, and the payouts the organizer hands out from the prize
-- pool. Depends only on 0001 (profiles) and 0010 (groups, roster,
-- is_active_group_member); independent of every other reserved migration
-- and of 0009.
--
-- Load-bearing properties:
--
-- 1. SEPARATE FROM CASH. Nothing here references game_sessions,
--    session_entries or session_settlements, and the cash leaderboard never
--    reads these tables. Tournament results have their own leaderboard
--    (api/games_tournaments.py), recomputed from these raw rows on request
--    and never stored.
-- 2. PAYOUT MATH LIVES IN PYTHON. The payout rows are the record of what
--    the organizer owes each finisher, written once by the API at finish
--    time after it has checked that they sum to the prize pool exactly. The
--    prize pool itself is derived from the entrant rows, never stored.
-- 3. CLOSED-WRITE RLS, exactly like 0010: active members SELECT, nobody
--    writes except the FastAPI service connection.
-- 4. STRICT SEPARATION FROM TRAINING DATA: nothing references attempts,
--    skill_stats, play_* or XP.
-- 5. NO TIES. A finishing place belongs to at most one player per
--    tournament (unique index). A chop is recorded as a fixed-amount payout
--    structure, never as two players sharing a place.
--
-- Money is integer cents. Idempotent: safe to re-run after a partial apply.

create table if not exists public.group_tournaments (
  id               uuid primary key default gen_random_uuid(),
  group_id         uuid not null references public.poker_groups(id) on delete cascade,
  tournament_date  date not null,
  name             text check (name is null or length(name) between 1 and 80),
  currency         char(3) not null,
  buyin_cents      integer not null check (buyin_cents between 1 and 1000000),
  -- null = this tournament has no add-on.
  addon_cents      integer check (addon_cents is null or addon_cents between 1 and 1000000),
  status           text not null default 'open' check (status in ('open', 'finished', 'void')),
  -- How the owner expressed the structure; the resolved cents are on the
  -- payout rows. Set exactly when the tournament is finished.
  payout_mode      text check (payout_mode in ('percent', 'amount')),
  finished_at      timestamptz,
  created_by       uuid not null references public.profiles(id),
  created_at       timestamptz not null default now(),
  check ((status = 'finished') = (finished_at is not null)),
  check ((status = 'finished') = (payout_mode is not null))
);

create index if not exists group_tournaments_by_group
  on public.group_tournaments (group_id, tournament_date desc);

create table if not exists public.tournament_entrants (
  id             bigint generated always as identity primary key,
  tournament_id  uuid not null references public.group_tournaments(id) on delete cascade,
  player_id      uuid not null references public.group_players(id),
  reentries      integer not null default 0 check (reentries between 0 and 20),
  addons         integer not null default 0 check (addons between 0 and 5),
  finish_place   integer check (finish_place is null or finish_place between 1 and 60),
  created_at     timestamptz not null default now(),
  unique (tournament_id, player_id)
);

-- Ties are refused by the schema, not just the API.
create unique index if not exists tournament_entrants_one_player_per_place
  on public.tournament_entrants (tournament_id, finish_place)
  where finish_place is not null;

create table if not exists public.tournament_payouts (
  id             bigint generated always as identity primary key,
  tournament_id  uuid not null references public.group_tournaments(id) on delete cascade,
  place          integer not null check (place between 1 and 60),
  player_id      uuid not null references public.group_players(id),
  amount_cents   integer not null check (amount_cents > 0),
  -- The share as entered, in basis points, when the structure was percent.
  share_bp       integer check (share_bp is null or share_bp between 1 and 10000),
  paid_at        timestamptz,
  created_at     timestamptz not null default now(),
  unique (tournament_id, place),
  unique (tournament_id, player_id)
);

-- ---------------------------------------------------------------------
-- RLS — member-only SELECT, no write policies at all
-- ---------------------------------------------------------------------

alter table public.group_tournaments   enable row level security;
alter table public.tournament_entrants enable row level security;
alter table public.tournament_payouts  enable row level security;

-- Supabase's default privileges grant anon/authenticated everything and
-- leave RLS to say no. Narrow the grants too (as 0004 does), so a future
-- policy typo cannot open a write path: authenticated may only SELECT.
revoke all on table public.group_tournaments   from anon, authenticated;
revoke all on table public.tournament_entrants from anon, authenticated;
revoke all on table public.tournament_payouts  from anon, authenticated;
grant select on table public.group_tournaments   to authenticated;
grant select on table public.tournament_entrants to authenticated;
grant select on table public.tournament_payouts  to authenticated;

drop policy if exists "members read tournaments" on public.group_tournaments;
create policy "members read tournaments" on public.group_tournaments
  for select to authenticated
  using (public.is_active_group_member(group_id));

drop policy if exists "members read tournament entrants" on public.tournament_entrants;
create policy "members read tournament entrants" on public.tournament_entrants
  for select to authenticated
  using (public.is_active_group_member(
    (select t.group_id from public.group_tournaments t where t.id = tournament_id)
  ));

drop policy if exists "members read tournament payouts" on public.tournament_payouts;
create policy "members read tournament payouts" on public.tournament_payouts
  for select to authenticated
  using (public.is_active_group_member(
    (select t.group_id from public.group_tournaments t where t.id = tournament_id)
  ));
