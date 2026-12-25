# Local Supabase dev/test stack

A full copy of PotLuck's backend that runs on your machine in Docker: Postgres
with every migration and `seed.sql` applied, Supabase Auth, the REST API and
Studio. `npm run dev:local` points the app at it, so development and testing
never write to production. Issue #53.

## Prerequisites

- Docker Desktop, running.
- Supabase CLI: `brew install supabase/tap/supabase` (built and tested on 3.8.0).
- `npm ci`, and the Python venv for the API (`.venv`, or the main checkout's when
  you are in a git worktree).

## Runbook

```bash
npm run localdb:up      # start the stack; safe to rerun
npm run dev:local       # Next on http://localhost:3100, API on :8011
#   sign in at http://localhost:3100/login as player1@potluck.local or
#   player2@potluck.local - passwords are in .env.localdev.users
npm run localdb:reset   # wipe the local DB back to migrations + seed, recreate users
npm run localdb:down    # stop (keeps data); add -- --purge to delete the data too
npm run test:localdb    # guard tests (no Docker needed)
```

The first `localdb:up` downloads the Supabase images (a few GB).

| What | Where |
|---|---|
| App (Next) | http://localhost:3100 |
| API (FastAPI) | http://localhost:8011 (Next proxies `/api/*` to it) |
| Supabase API / Auth | http://127.0.0.1:54321 |
| Postgres | `postgresql://postgres:postgres@127.0.0.1:54322/postgres` |
| Studio (browse the local DB) | http://127.0.0.1:54323 |
| Mailpit (emails auth would send) | http://127.0.0.1:54324 |

Ports 3000 and 8000 are avoided on purpose: other projects on this machine use them.

Query the local DB without a host `psql`:

```bash
docker exec supabase_db_potluck-local psql -U postgres -c "select count(*) from play_decisions"
```

## Files

| File | Committed? | What |
|---|---|---|
| `supabase/config.toml` | yes | Local stack config: project `potluck-local`, site URL `:3100`, ES256 signing, no analytics/edge functions |
| `supabase/signing_keys.json` | **no** (git-ignored) | Private ES256 key local auth signs with; `up.sh` generates it |
| `.env.localdev` | **no** (`.env*`) | Env for `dev:local`, written by `env.sh` from `supabase status`, mode 600 |
| `.env.localdev.users` | **no** (`.env*`) | Test-user emails and passwords, mode 600 |
| `.env.localdev.example` | yes | The shape of `.env.localdev` |

## Why local tokens are ES256

`api/deps.py` verifies tokens only as ES256/RS256 against the JWKS endpoint.
`config.toml` sets `auth.signing_keys_path`, so local auth signs ES256 and
publishes the public key at `http://127.0.0.1:54321/auth/v1/.well-known/jwks.json`,
and the API accepts local tokens with no code change.

## The production guard

Every script sources `guard.sh` and runs it before anything that could touch a
database (docker, supabase, curl, psql, node). It refuses (exit 2) when:

1. a target (`SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `DATABASE_URL`,
   `DIRECT_URL`, `API_URL`, or any `*_URL` in `.env.localdev`) has a host other
   than `127.0.0.1`, `localhost` or `::1`;
2. any target or `.env.localdev` value contains the production host or project
   ref, read at runtime and in memory only from `.env.local` (it prints variable
   names, never values);
3. a name in `.env.local` is missing from `.env.localdev`. Next and uvicorn
   don't overwrite exported variables, so `dev:local` exports every
   `.env.localdev` key, and a missing one would fall through to production.
   Fix: add the name to `.env.localdev` (`env.sh` keeps hand-added keys).
4. `supabase/` is linked to a remote project (`supabase/.temp/project-ref`).

## Never

- **Never run `supabase test db`.** `supabase/tests/` are psql scripts, not pgTAP.
- **Never `supabase link`, `supabase db push`, `supabase config push` or
  `db reset --remote` from this setup.** It is local-only by design.
- Never insert into `auth.users` with SQL. Create users through the auth API
  (`users.mjs`) so the `profiles` trigger runs.

## Troubleshooting

- *"Docker is not running"*: start Docker Desktop.
- *"is set in .env.local but not in .env.localdev"*: see guard rule 3.
- *Signed in but the API returns 401*: check that
  `curl -s 127.0.0.1:54321/auth/v1/.well-known/jwks.json` lists an `"alg":"ES256"`
  key. If it doesn't, run `npm run localdb:down && npm run localdb:up`.
- `dev:local` deletes `.next/` at every start, so nothing compiled against
  production env can be served. Do the same (`rm -rf .next`) before you go back
  to plain `npm run dev`.
