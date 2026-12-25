-- 0017_m12a_coach_explanations.sql — cache for coach explanations (#57, M12A).
--
-- One row per (decision, mode, prompt version, model): the text the coach
-- produced for that decision, so the same explanation is never generated
-- twice. Changing PROMPT_VERSION (api/coach/prompt.py) or the configured
-- engine model changes the key, so stale text is never served.
--
--   * Writes: FastAPI on the `postgres` connection (api/db.py), which owns
--     this table and so bypasses RLS (RLS is deliberately NOT forced). No
--     write policy or write grant exists for the API roles.
--   * Reads: authenticated users may SELECT only their own rows.
--   * Integrity: (decision_id, user_id) references play_decisions(id, user_id),
--     so an explanation can only be stored under the decision's owner, and
--     deleting a decision, hand, session or profile removes its explanations.
--   * Grants: same pattern as 0004/0016 — revoke everything from anon and
--     authenticated, grant authenticated SELECT back.
--
-- Depends on 0001 (profiles) and 0004 (play_decisions) only; independent of
-- 0011-0016 and 0018-0019. Idempotent: safe to run twice.
--
-- Applied to the local stack only. Production apply needs the owner's
-- explicit approval.
--
-- To undo:
--   drop table if exists public.coach_explanations;

create table if not exists public.coach_explanations (
  id             uuid primary key default gen_random_uuid(),
  decision_id    uuid not null,
  user_id        uuid not null references public.profiles(id) on delete cascade,
  mode           text not null check (mode in ('live', 'review')),
  prompt_version text not null check (char_length(prompt_version) between 1 and 64),
  model          text not null check (char_length(model) between 1 and 128),
  text           text not null check (char_length(btrim(text)) > 0 and char_length(text) <= 4000),
  source         text not null check (source in ('llm', 'llm_retry', 'template')),
  created_at     timestamptz not null default now(),
  foreign key (decision_id, user_id)
    references public.play_decisions(id, user_id) on delete cascade,
  constraint coach_explanations_cache_key
    unique (decision_id, mode, prompt_version, model)
);

create index if not exists coach_explanations_user_idx
  on public.coach_explanations (user_id, created_at desc);

alter table public.coach_explanations enable row level security;

drop policy if exists "read own coach explanations" on public.coach_explanations;
create policy "read own coach explanations"
  on public.coach_explanations
  for select
  to authenticated
  using (user_id = auth.uid());

revoke all on table public.coach_explanations from anon, authenticated;
grant select on table public.coach_explanations to authenticated;
grant all privileges on table public.coach_explanations to service_role;

comment on table public.coach_explanations is
  'Cache of coach explanations, one per (decision, mode, prompt_version, model). '
  'Written by FastAPI as the table owner; users read their own rows. '
  'Local only until the owner approves a production apply.';
comment on column public.coach_explanations.source is
  'Where the text came from: llm, llm_retry (LLM after a retry) or template (deterministic fallback).';
