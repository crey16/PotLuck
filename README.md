# PotLuck

PotLuck is a poker training web app: short Duolingo-style lessons, ten
generator-backed math and strategy drills, preflop range charts, and a `/play`
mode where you play full hands and every decision is graded against
precomputed solver output. Around that sit the social pieces — friends, a live
XP leaderboard, public profiles, streaks — and a separate home-game tracker
(`/games`) for real cash games, whose ledger is kept strictly apart from all
training data.

**Live:** https://potluck-poker.vercel.app

## Architecture

Solid boxes and edges are built and on `main`. Dashed ones, in the "Planned"
group, are not on `main` yet — see the linked issues.

```mermaid
flowchart LR
    browser["Browser<br/>(installable PWA)"]

    subgraph vercel["Vercel"]
        next["Next.js 16 App Router<br/>pages, middleware, static solve files"]
        api["FastAPI<br/>Vercel Python function<br/>api/index.py"]
        metrics["/api/metrics<br/>Prometheus text, token-gated"]
    end

    subgraph supabase["Supabase"]
        auth["Supabase Auth"]
        pg[("Postgres<br/>RLS on every user table")]
        rt["Supabase Realtime"]
    end

    subgraph offline["Offline, dev machine only"]
        solver["Solver pipeline<br/>solver/ (Rust + TypeScript)"]
        pack["solver/pack/<br/>committed solve pack"]
    end

    subgraph ci["GitHub Actions CI"]
        jobs["npm test, lint, build<br/>pytest api/<br/>cargo test solver/"]
    end

    containers["Container build<br/>docker/*.Dockerfile, compose.yaml"]

    subgraph planned["Planned, not on main"]
        k8s["Kubernetes deploy<br/>issue 7"]
        queue["Distributed solver job queue<br/>issue 3"]
        grafana["Grafana dashboards<br/>issue 20"]
        k6["k6 load test<br/>issue 21"]
    end

    browser -->|"pages"| next
    browser -->|"/api/* rewrite"| api
    browser -->|"sign-in, session"| auth
    browser -->|"RLS-secured reads"| pg
    browser -->|"live leaderboard, live sessions"| rt
    api -->|"all writes, pooled"| pg
    api -->|"verify JWT"| auth
    api --- metrics
    rt --- pg
    solver --> pack
    pack -->|"read by the API to grade"| api
    pack -->|"synced to public/solves/ at build"| next
    containers -.->|"images for"| k8s
    queue -.-> solver
    grafana -.->|"queries"| metrics
    k6 -.->|"drives"| api

    classDef plannedNode stroke-dasharray: 5 5
    class k8s,queue,grafana,k6 plannedNode
```

How the pieces divide the work:

- **Writes go through FastAPI; reads may go direct.** The browser reads
  RLS-secured rows straight from Supabase (leaderboards, profiles, history);
  anything that awards XP, grades a decision or changes a ledger is a FastAPI
  route. The home-game tables have member-`SELECT`-only RLS policies, so the
  API is the only write path to them.
- **No WebSockets on Vercel Python**, so live features (the leaderboard, live
  game sessions) use Supabase Realtime from the browser.
- **The solve pack lives in `solver/pack/`, not `public/`.** Vercel strips
  `public/` from the Python function bundle, so the API reads the committed
  pack, and `scripts/sync-solve-pack.mjs` copies it into `public/solves/`
  (git-ignored, content-addressed paths) at build and dev time for the browser.
- **`/api/metrics`** (`api/metrics.py`) exposes Prometheus metrics recorded by
  the request middleware in `api/observability.py`. It returns 404 unless
  `METRICS_TOKEN` is set, and is off on Vercel, where per-instance counters
  would be meaningless. Names and labels are frozen in
  `infra/metrics-contract.md`.
- **The API surface is the code.** The routers in `api/*.py` are the only
  source of truth for endpoints; there is deliberately no hand-maintained
  route list.

## Stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4 |
| API | Python 3.13, FastAPI, psycopg 3 (pooled), PyJWT, prometheus-client |
| Data and auth | Supabase Postgres with RLS, Supabase Auth, Supabase Realtime |
| Hosting | Vercel (Next.js plus FastAPI as a Python function); `main` auto-deploys |
| Offline solving | Rust crate on `postflop-solver`, plus TypeScript preflop and push/fold tooling |
| CI | GitHub Actions: web, api and solver jobs |
| Containers | Dockerfiles for web and api, `compose.yaml` for a local production-like stack |

## Repository layout

| Path | What it holds |
|---|---|
| `app/` | Next.js routes: learn, drill, daily, placement, play, ranges, reference, friends, leaderboard, profiles, games |
| `components/` | React components grouped by feature (drill, play, learn, games, social, ui, pwa) |
| `lib/` | Client-side logic: the poker engine (`lib/poker`), drill generators, play grading and review, Supabase clients and RLS reads |
| `api/` | FastAPI app (`api/index.py`), one router per feature, and its pytest suite |
| `supabase/` | Ordered SQL migrations, seed data and SQL test fixtures |
| `solver/` | Offline solver pipeline, flop sampling, accuracy tooling and the committed solve pack |
| `scripts/` | Build helpers (solve-pack sync, bundle and perf measurement) and the home-game importer |
| `public/` | Static assets, PWA icons and the service worker |
| `docker/` | `api.Dockerfile` and `web.Dockerfile` |
| `infra/` | The `/api/metrics` contract |
| `.github/` | The CI workflow |
| `.githooks/` | A `commit-msg` hook |

## Running locally

Requires Node 22, Python 3.13 and a Supabase project with the migrations in
`supabase/migrations/` applied in order.

```sh
npm ci
python3 -m venv .venv && .venv/bin/pip install -r api/requirements.txt
cp .env.example .env.local   # then fill in the values
npm run dev:all              # Next.js dev server + uvicorn, together
```

`.env.local` is git-ignored. The variables, as listed in `.env.example`:

- `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` — browser-safe; RLS protects the data
- `SUPABASE_SERVICE_ROLE_KEY` — **server only**, bypasses RLS, never in the browser bundle
- `DATABASE_URL` — the pooler connection string the API uses at request time
- `DIRECT_URL` — the direct connection, for migrations only
- `NEXT_PUBLIC_SITE_URL`, `CONTENT_VERSION`
- `METRICS_TOKEN` (optional) — enables `/api/metrics`

Two local traps worth knowing:

- In development, `next.config.ts` proxies `/api/*` to uvicorn on
  **`API_PORT`** (default 8000). If something else holds 8000, the proxy
  silently talks to it; run `API_PORT=8011 npm run dev:all` to move both sides.
- If every API request returns 401, Python probably cannot verify TLS when
  fetching the Supabase JWKS; point `SSL_CERT_FILE` at a CA bundle.

**Container path.** `compose.yaml` builds the Next.js standalone server and
the API service, with the web container proxying `/api/*` to the API by
service name:

```sh
docker compose --env-file .env.local build
docker compose --env-file .env.local up -d   # http://localhost:3000
```

`--env-file` matters at build time: `NEXT_PUBLIC_*` values are inlined into
the browser bundle. Server-only secrets reach the containers at runtime only.

## Testing

```sh
npm test                           # the whole TypeScript suite (node:test via tsx)
npx tsx --test lib/poker/*.test.ts # the poker-engine regression suite
.venv/bin/python -m pytest api -q  # API tests; no database or secrets needed
(cd solver && cargo test --locked) # compiles the offline solver crate
```

`.github/workflows/ci.yml` runs all three on every pull request and push to
`main`: web (`npm test`, `npm run lint`, `npm run build`), api (pytest) and
solver (`cargo test`). The solver crate has no Rust unit tests yet, so that job
is a compile check against `Cargo.lock`.

## Correctness rules worth knowing

Poker math fails quietly: a wrong answer usually looks plausible. The code and
tests enforce these:

- **One betting convention.** `pot` is the total pot after villain's bet;
  `call` is what it costs you. Functions taking the pot before the bet say
  `potBefore` in their name.
- **Out counts come from the evaluator, never a table.** A "nine-out flush
  draw" is wrong whenever a card that pairs the board gives villain a full
  house, and a hand made by the board alone is nobody's out.
- **The ×4 rule overstates above eight outs** (it double-counts runouts that
  hit on both cards), so the engine uses a corrected version. In the beginner
  outs drill, a spot is only dealt if the named draw has exactly the out count
  its label implies.
- **Preflop charts are labelled as approximations.** They are solver-shaped
  reference ranges, not solver output.
- **Unknown EV is not zero.** A decision with no EV to grade against is left
  out of the score, never scored as perfect, and the app never derives an
  absolute action EV from the EV losses the pack actually exports.
- **Measurement noise is subtracted before grading.** Preflop solver EVs are
  indexed by the 169 hand classes, not by combo, and each carries a measured
  standard error that grading subtracts from the loss.
- **Push/fold is chip EV, not ICM**, and every surface that shows it says so.

The `lib/poker` tests encode bugs that were found and fixed; if one fails,
the engine is wrong, not the test.

## Solver

The solver pipeline in `solver/` was **AI-generated and is not the author's
own work.** Its Rust crate builds on the open-source
[`postflop-solver`](https://github.com/b-inary/postflop-solver) crate by
b-inary, which is licensed **AGPL-3.0**; `solver/Cargo.toml` pulls it as a
git dependency with its default features off and `rayon` on. The pipeline is
offline tooling only: the binary runs on a development machine and never
ships to production. What ships is its exported data — the committed solve
pack in `solver/pack/`, which the API reads to grade `/play` decisions and
the browser loads from `public/solves/`.

The planned parallelization and distributed job-queue work —
[#3](https://github.com/crey16/PotLuck/issues/3) and
[#4](https://github.com/crey16/PotLuck/issues/4) — is not done yet. Like the
rest of this repository, it is being built with AI coding agents; each piece
ships with a design document recording what was chosen, why, and the
alternatives considered.

## Measured results

None are published here yet. Numbers will be added only from committed
sources, each linked to the file it comes from:

- solver profiling and benchmarks — `PROFILING.md`, from
  [#4](https://github.com/crey16/PotLuck/issues/4)
- load-test results — `loadtest/results/`, from
  [#21](https://github.com/crey16/PotLuck/issues/21)
- the Kubernetes deployment — from
  [#7](https://github.com/crey16/PotLuck/issues/7)

Until those land, this README makes no performance claims.
