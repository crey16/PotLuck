-- 0011_m15_payments.sql — payment handles for home-game players (#11).
--
-- A claimed roster player may store a Venmo username, a Cash App $Cashtag
-- and/or a PayPal.me name; the settle-up list turns each transfer into a
-- tap-to-pay link to the payee. No money moves through the app.
--
-- Depends only on 0001 (profiles) and 0010 (group_players,
-- is_active_group_member). Independent of 0009 and of 0012-0019, so it
-- applies in any order relative to them. Idempotent: safe to re-run after
-- a partial apply.
--
-- Load-bearing properties:
--
-- 1. ONLY THE CLAIMER'S SAY-SO. A handle is the destination of real money.
--    The API writes it only for the user who claimed the roster row, and
--    records that user here. The read policy shows a handle only while
--    that same user STILL holds the claim — if the claim moves or the
--    account is deleted (on delete cascade), a stale handle can never be
--    shown as someone else's payment address.
-- 2. CLOSED-WRITE RLS, like every 0010 table. Active members SELECT;
--    there are no INSERT/UPDATE/DELETE policies. Writes go through
--    api/games_payments.py on the service connection.
-- 3. HANDLES ARE INTERPOLATED INTO URLS. The CHECK repeats the API's
--    strict ASCII charset per provider (api/games_payments.py and
--    lib/games/payments.ts carry the same patterns — keep all three
--    identical), so nothing URL-significant can be stored even by a write
--    that bypasses the API.
-- 4. STRICT SEPARATION FROM TRAINING DATA. Nothing here references
--    attempts, skill_stats, play_* or XP/streak columns.

create table if not exists public.group_player_payment_handles (
  player_id   uuid not null references public.group_players(id) on delete cascade,
  -- Whose say-so the handle carries: the claimer at write time.
  user_id     uuid not null references public.profiles(id) on delete cascade,
  provider    text not null check (provider in ('venmo', 'cashapp', 'paypal')),
  handle      text not null,
  updated_at  timestamptz not null default now(),
  primary key (player_id, provider),
  constraint group_player_payment_handles_handle_format check (
    (provider = 'venmo'   and handle ~ '^[A-Za-z0-9_-]{5,30}$')
    or (provider = 'cashapp' and handle ~ '^[A-Za-z0-9_]{1,20}$'
                             and handle ~ '[A-Za-z]')
    or (provider = 'paypal'  and handle ~ '^[A-Za-z0-9]{1,20}$')
  )
);

alter table public.group_player_payment_handles enable row level security;

drop policy if exists "members read claimed payment handles"
  on public.group_player_payment_handles;

create policy "members read claimed payment handles"
  on public.group_player_payment_handles
  for select to authenticated
  using (
    exists (
      select 1 from public.group_players gp
      where gp.id = group_player_payment_handles.player_id
        and gp.claimed_by_user_id = group_player_payment_handles.user_id
        and public.is_active_group_member(gp.group_id)
    )
  );
