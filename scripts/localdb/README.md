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
npm run localdb:up      # start the stack, or reuse it if running; safe to rerun from any worktree
npm run dev:local       # Next on http://localhost:3100, API on :8011
#   sign in at http://localhost:3100/login as player1@potluck.local or
#   player2@potluck.local - passwords are in .env.localdev.users
npm run localdb:reset   # wipe the local DB back to migrations + seed, recreate users with NEW passwords
npm run localdb:down    # stop (keeps data); add -- --purge to delete the data too
npm run test:localdb    # guard, shared-state, migration-ledger and users tests (no Docker needed)
bash scripts/localdb/apply-migration.sh supabase/migrations/NNNN_name.sql   # add ONE new migration, keep data and passwords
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

## Several worktrees, one stack

There is one local stack per machine (`potluck-local`). Any number of worktrees
can run `npm run localdb:up`, even at the same time:

- They take turns on a lock (`~/.potluck-localdb/lock`). If a script dies, its
  stale lock is cleared automatically.
- If the stack is already running, `up.sh` reuses it instead of restarting it.
- The private signing key and the test-user passwords are kept **once**, in
  `~/.potluck-localdb/` (mode 700, files 600). Each worktree gets a copy of the
  key in `supabase/signing_keys.json`, and its `.env.localdev.users` is a
  symlink to the shared `users.env`.
- If the stack is running, its auth container's key is the source of truth and
  becomes the shared key. Otherwise the shared key is used, then this
  checkout's own key, and a new key is generated only when none exists.
- **Nothing rotates on `up.sh`.** Users that exist keep their passwords. Users
  that are missing are created with the stored passwords. Only `localdb:reset`
  issues new passwords, and every worktree sees them through its symlink.
- The stack serves the migrations of whichever worktree started it (or last ran
  `localdb:reset`), plus any added with `apply-migration.sh`.

### A branch that adds a migration

A branch adding a migration uses `apply-migration.sh`; reset is optional.

```bash
bash scripts/localdb/apply-migration.sh supabase/migrations/0017_m12a_coach_explanations.sql
```

- It runs the production guard first, then applies the file **and** records its
  version in Supabase's ledger (`supabase_migrations.schema_migrations`) in
  **one** transaction. If the SQL fails, neither happens.
- It is idempotent: if the version is already in the ledger it prints
  `skipped` and runs nothing. The ledger is locked while it checks, so two
  worktrees can't both apply the same file.
- It keeps all data and does **not** rotate the test-user passwords, unlike
  `localdb:reset`, so other worktrees are not disturbed.
- It refuses a file outside this checkout's `supabase/migrations/`, a name that
  is not `NNNN_name.sql`, or a file with its own `BEGIN`/`COMMIT`.

`check.sh` (run by `up` and `reset`) fails only when a migration file in **this**
checkout is missing from the ledger. Versions in the ledger that this checkout
doesn't have, because another worktree added them, are listed as a `note`.

## Running the coach locally

The coach (M12A) needs the owner's inference engine on `127.0.0.1:8090`. Its
`ENGINE_URL` and `ENGINE_API_KEY` are **exported for one run, never put in
`.env.localdev`** (`dev.sh` refuses to start if they are there, because a
value in that file would silently beat the exported one):

```bash
ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY="$(cat <keyfile>)" npm run dev:local
```

How the coach works: [`api/coach/EXPLAINER.md`](../../api/coach/EXPLAINER.md).
The full engine-up-and-down check: [`scripts/coach-e2e/README.md`](../coach-e2e/README.md).

## Files

| File | Committed? | What |
|---|---|---|
| `supabase/config.toml` | yes | Local stack config: project `potluck-local`, site URL `:3100`, ES256 signing, no analytics/edge functions |
| `~/.potluck-localdb/signing_keys.json` | outside the repo | The ONE private ES256 key local auth signs with (600) |
| `~/.potluck-localdb/users.env` | outside the repo | The ONE copy of the test-user emails and passwords (600) |
| `supabase/signing_keys.json` | **no** (git-ignored) | This worktree's copy of the shared key (the CLI reads it here) |
| `.env.localdev` | **no** (`.env*`) | Env for `dev:local`, written by `env.sh` from `supabase status`, mode 600 |
| `.env.localdev.users` | **no** (`.env*`) | Symlink to `~/.potluck-localdb/users.env` |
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
   `DIRECT_URL`, `API_URL`, or any `*_URL` in `.env.localdev`) would connect
   anywhere other than `127.0.0.1`, `localhost` or `::1`. Every host counts:
   all hosts in a libpq multi-host list (`h1:p1,h2:p2`) and every `host=` /
   `hostaddr=` query parameter. URLs whose authority contains a backslash or
   more than one `@` (`http://evil\@127.0.0.1`) are refused outright, because
   parsers disagree about which host those name;
2. any target or `.env.localdev` value contains the production host or project
   ref, read at runtime and in memory only from `.env.local` (it prints variable
   names, never values);
3. a name in `.env.local` is missing from `.env.localdev`. Next and uvicorn
   don't overwrite exported variables, so `dev:local` exports every
   `.env.localdev` key, and a missing one would fall through to production.
   Fix: add the name to `.env.localdev` (`env.sh` keeps hand-added keys).
4. `supabase/` is linked to a remote project (`supabase/.temp/project-ref`).
5. (`dev.sh` only) `.env.localdev` defines `ENGINE_URL` or `ENGINE_API_KEY`.
   Export them for the run instead (see "Running the coach locally").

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
