#!/usr/bin/env bash
# Build the PotLuck schema inside the LOCAL cluster's throwaway Postgres
# (deploy/k8s/overlays/local/postgres.yaml) so the authenticated scenarios
# have something real to write to. Synthetic data only: the repo's own
# migrations and supabase/seed.sql (learning content), nothing else.
#
#   loadtest/k8s/seed.sh
#
# Refuses unless kubectl points at a local cluster AND the api's DATABASE_URL
# names the in-cluster `postgres` Service — so it can never touch Supabase.
# Not idempotent by design: the database is an emptyDir, so to start over,
# delete the postgres pod (`kubectl -n potluck delete pod -l
# app.kubernetes.io/name=postgres`) and run this again.
set -euo pipefail

NS=potluck
root="$(cd "$(dirname "$0")/../.." && pwd)"
ctx="$(kubectl config current-context)"
case "$ctx" in
  k3d-*|kind-*|docker-desktop|minikube) ;;
  *) echo "refusing: current context '$ctx' does not look like a local cluster" >&2; exit 1 ;;
esac

db_url="$(kubectl -n "$NS" get secret potluck-api -o jsonpath='{.data.DATABASE_URL}' | base64 -d)"
case "$db_url" in
  postgresql://*@postgres:5432/*) ;;
  *) echo "refusing: the api's DATABASE_URL does not point at the in-cluster throwaway postgres" >&2; exit 1 ;;
esac
unset db_url

pod="$(kubectl -n "$NS" get pod -l app.kubernetes.io/name=postgres -o jsonpath='{.items[0].metadata.name}')"
psql() { kubectl -n "$NS" exec -i "$pod" -- psql -q -v ON_ERROR_STOP=1 -U potluck -d potluck "$@"; }

if [ "$(psql -tAc "select to_regclass('public.profiles') is not null")" = "t" ]; then
  echo "schema already present in $pod; delete the pod to start from empty" >&2
  exit 1
fi

# The few Supabase-provided objects the migrations reference, and nothing
# more: the roles RLS policies name, an auth.users table (whose insert
# trigger creates profiles), auth.uid(), and the Realtime publication. Same
# shim as supabase/tests/verify_m8_play_history.py. The api connects as the
# database owner, as it does in production, so RLS does not apply to it.
psql <<'SQL'
create extension if not exists pgcrypto;
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
create schema auth;
create table auth.users (
  id uuid primary key default gen_random_uuid(),
  email text,
  raw_user_meta_data jsonb not null default '{}'::jsonb
);
create function auth.uid() returns uuid language sql stable as $$
  select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid
$$;
create publication supabase_realtime;
SQL

for f in "$root"/supabase/migrations/[0-9]*.sql; do
  echo "applying $(basename "$f")"
  psql < "$f"
done
echo "applying seed.sql"
psql < "$root/supabase/seed.sql"

psql -tAc "select 'modules=' || count(*) from public.modules
           union all select 'lessons=' || count(*) from public.lessons
           union all select 'solve_packs=' || string_agg(id || ':' || content_hash, ',') from public.play_solve_packs"
