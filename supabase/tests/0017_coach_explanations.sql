-- 0017_coach_explanations.sql: self-contained psql test for the coach
-- explanation cache (supabase/migrations/0017_m12a_coach_explanations.sql).
--
-- Run against the LOCAL stack only (the host has no psql):
--   docker exec -i supabase_db_potluck-local psql -U postgres -X -q < supabase/tests/0017_coach_explanations.sql
-- Prints ALL PASS and exits 0, or stops at the first 'FAIL: ...' with a
-- non-zero exit. Everything runs in one transaction that is rolled back, so
-- no rows are left behind. Needs the seeded player1/player2 users
-- (npm run localdb:up or localdb:reset); never inserts into auth.users.

\set ON_ERROR_STOP 1
begin;

-- ---- catalog: table, RLS on and not forced, owner ----
do $$
declare r record;
begin
  if to_regclass('public.coach_explanations') is null then
    raise exception 'FAIL: table public.coach_explanations does not exist (apply 0017)';
  end if;
  select relrowsecurity, relforcerowsecurity into r
    from pg_class where oid = 'public.coach_explanations'::regclass;
  if not r.relrowsecurity then raise exception 'FAIL: RLS not enabled'; end if;
  if r.relforcerowsecurity then raise exception 'FAIL: RLS is forced (would block API writes)'; end if;
  if (select tableowner from pg_tables where schemaname = 'public' and tablename = 'coach_explanations') <> 'postgres' then
    raise exception 'FAIL: table owner is not postgres';
  end if;
end $$;

-- ---- grants: anon nothing, authenticated exactly SELECT ----
do $$
declare privs text;
begin
  if exists (select 1 from information_schema.role_table_grants
             where table_schema = 'public' and table_name = 'coach_explanations' and grantee = 'anon') then
    raise exception 'FAIL: anon has grants on coach_explanations';
  end if;
  select string_agg(privilege_type, ',' order by privilege_type) into privs
    from information_schema.role_table_grants
   where table_schema = 'public' and table_name = 'coach_explanations' and grantee = 'authenticated';
  if privs is distinct from 'SELECT' then
    raise exception 'FAIL: authenticated grants are %, expected SELECT only', coalesce(privs, '(none)');
  end if;
end $$;

-- ---- setup: seeded users and one decision chain each ----
do $$
begin
  if (select count(*) from auth.users where email in ('player1@potluck.local', 'player2@potluck.local')) <> 2 then
    raise exception 'FAIL: seeded users player1/player2 missing; run npm run localdb:up (or localdb:reset)';
  end if;
end $$;

create function pg_temp.mk_decision(u uuid) returns uuid language plpgsql as $f$
declare s uuid; h uuid; d uuid; pack text := 'potluck:m6:srp-btn-bb:v1';
begin
  insert into public.play_sessions (user_id, client_session_id, solve_pack_id, config_snapshot,
    solution_profile_id, solution_version, table_size, hero_positions, matchup_positions,
    starting_spot, stack_depth_bb, rake_model, ev_model)
  values (u, gen_random_uuid(), pack, '{}', 't', 't', 2, '{BTN}', '{BB}', 'srp-btn-bb', 100, 'none', 'chip')
  returning id into s;
  insert into public.play_hands (user_id, session_id, client_hand_id, source_hand_id, solve_pack_id,
    hand_index, hero_position, opponent_positions, spot, stack_depth_bb, starting_street, starting_node_id)
  values (u, s, gen_random_uuid(), 't', pack, 0, 'BTN', '{BB}', 'srp-btn-bb', 100, 'preflop', 'root')
  returning id into h;
  insert into public.play_decisions (user_id, hand_id, client_decision_id, solve_pack_id, solve_node_id,
    decision_index, position, spot, stack_depth_bb, street, chosen_action_code, grading_source,
    grading_status, verdict)
  values (u, h, gen_random_uuid(), pack, 'root', 0, 'BTN', 'srp-btn-bb', 100, 'preflop', 'r',
    'ungraded', 'ungraded', 'ungraded')
  returning id into d;
  return d;
end $f$;

create temp table t (a uuid, b uuid, da uuid, db uuid);
insert into t select x.a, x.b, pg_temp.mk_decision(x.a), pg_temp.mk_decision(x.b) from
  (select (select id from auth.users where email = 'player1@potluck.local') a,
          (select id from auth.users where email = 'player2@potluck.local') b) x;
grant select on t to authenticated, anon;

-- ---- as postgres (the API role, table owner) ----
insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
select da, a, 'review', 'coach-prompt:v1', 'smollm2-1.7b-instruct-q8', 'Player1 text', 'llm' from t
union all
select db, b, 'review', 'coach-prompt:v1', 'smollm2-1.7b-instruct-q8', 'Player2 text', 'template' from t;

do $$
declare n int;
begin
  -- explanation owner must own the decision (composite FK)
  begin
    insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, b, 'live', 'coach-prompt:v1', 'm', 'x', 'llm' from t;
    raise exception 'FAIL: cross-owner insert accepted';
  exception when foreign_key_violation then null; end;

  -- cache key is unique
  begin
    insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'review', 'coach-prompt:v1', 'smollm2-1.7b-instruct-q8', 'dup', 'llm' from t;
    raise exception 'FAIL: duplicate cache key accepted';
  exception when unique_violation then null; end;

  -- on conflict on the named constraint inserts nothing
  insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
  select da, a, 'review', 'coach-prompt:v1', 'smollm2-1.7b-instruct-q8', 'dup', 'llm' from t
  on conflict on constraint coach_explanations_cache_key do nothing;
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'FAIL: on conflict do nothing inserted % rows', n; end if;

  -- each key part distinguishes rows
  insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
  select da, a, 'live', 'coach-prompt:v1', 'smollm2-1.7b-instruct-q8', 'live text', 'llm' from t;
  insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
  select da, a, 'review', 'coach-prompt:v2', 'smollm2-1.7b-instruct-q8', 'v2 text', 'llm_retry' from t;
  insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
  select da, a, 'review', 'coach-prompt:v1', 'other-model', 'model text', 'template' from t;
  if (select count(*) from public.coach_explanations where user_id = (select a from t)) <> 4 then
    raise exception 'FAIL: distinct mode/prompt_version/model rows not all stored';
  end if;

  -- checks
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', 'm', 'x', 'bogus' from t; raise exception 'FAIL: bad source accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'drill', 'c', 'm', 'x', 'llm' from t; raise exception 'FAIL: bad mode accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', 'm', '   ', 'llm' from t; raise exception 'FAIL: blank text accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', 'm', E'\t\t', 'llm' from t; raise exception 'FAIL: tabs-only text accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', 'm', E'\n \r\n', 'llm' from t; raise exception 'FAIL: newlines-only text accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', 'm', repeat('x', 4001), 'llm' from t; raise exception 'FAIL: 4001-char text accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', '', 'm', 'x', 'llm' from t; raise exception 'FAIL: empty prompt_version accepted';
  exception when check_violation then null; end;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'c', repeat('m', 129), 'x', 'llm' from t; raise exception 'FAIL: 129-char model accepted';
  exception when check_violation then null; end;
end $$;

-- ---- as authenticated player1: own rows only, no writes ----
select set_config('request.jwt.claims', json_build_object('sub', a, 'role', 'authenticated')::text, true) from t \g /dev/null
set local role authenticated;
do $$
declare n int;
begin
  select count(*) into n from public.coach_explanations;
  if n <> 4 then raise exception 'FAIL: player1 sees % rows, expected 4', n; end if;
  if exists (select 1 from public.coach_explanations where user_id <> (select a from t)) then
    raise exception 'FAIL: player1 can see another user''s rows';
  end if;
  begin insert into public.coach_explanations (decision_id, user_id, mode, prompt_version, model, text, source)
    select da, a, 'live', 'v', 'm2', 'x', 'llm' from t; raise exception 'FAIL: authenticated insert allowed';
  exception when insufficient_privilege then null; end;
  begin update public.coach_explanations set text = 'hacked'; raise exception 'FAIL: authenticated update allowed';
  exception when insufficient_privilege then null; end;
  begin delete from public.coach_explanations; raise exception 'FAIL: authenticated delete allowed';
  exception when insufficient_privilege then null; end;
end $$;
reset role;

-- ---- as authenticated player2: sees only their row ----
select set_config('request.jwt.claims', json_build_object('sub', b, 'role', 'authenticated')::text, true) from t \g /dev/null
set local role authenticated;
do $$
begin
  if (select count(*) from public.coach_explanations) <> 1
     or not exists (select 1 from public.coach_explanations where text = 'Player2 text') then
    raise exception 'FAIL: player2 does not see exactly their own row';
  end if;
end $$;
reset role;

-- ---- as anon: no access ----
set local role anon;
do $$
begin
  perform 1 from public.coach_explanations;
  raise exception 'FAIL: anon can read coach_explanations';
exception when insufficient_privilege then null;
end $$;
reset role;

-- ---- cascade: deleting a decision removes only its explanations ----
delete from public.play_decisions where id = (select da from t);
do $$
begin
  if exists (select 1 from public.coach_explanations where decision_id = (select da from t)) then
    raise exception 'FAIL: explanations survived their decision being deleted';
  end if;
  if not exists (select 1 from public.coach_explanations where decision_id = (select db from t)) then
    raise exception 'FAIL: cascade removed another user''s explanation';
  end if;
end $$;

select 'ALL PASS';
rollback;
