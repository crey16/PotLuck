# PotLuck

PotLuck is a poker training web app. It has short Duolingo-style lessons, ten
generator-backed math and strategy drills, preflop range charts, and a `/play`
mode where you play full hands and every decision is graded against
precomputed solver output. Around that sit the social pieces (friends, a live
XP leaderboard, public profiles, streaks) and a separate home-game tracker
(`/games`) for real cash games. The tracker's ledger is kept strictly apart
from all training data.

**Live:** https://potluck-poker.vercel.app

**How it was built.** The solving engine is
[b-inary/postflop-solver](https://github.com/b-inary/postflop-solver)
(AGPL-3.0). Everything else was built by AI coding agents under the
repository owner's direction and reviewed through CI. See
[Credits](#credits).

## Architecture

**Production and the offline solver.** Dashed: the coach, which is off
unless an inference engine is configured.

```mermaid
flowchart TB
    browser["Browser<br/>(installable PWA)"]

    subgraph vercel["Production: Vercel"]
        next["Next.js 16 App Router"]
        api["FastAPI<br/>Python function"]
    end

    subgraph supabase["Supabase"]
        auth["Supabase Auth"]
        pg[("Postgres<br/>RLS on every user table")]
        rt["Supabase Realtime"]
    end

    engine["Coach inference engine<br/>separate local program"]

    subgraph offline["Offline, dev machine only"]
        queue[("Solver job queue<br/>its own Postgres")]
        workers["Python workers"]
        rootev["root-ev binary<br/>Rust, on postflop-solver"]
        evout["EV files<br/>.ev.json results"]
        playbin["potluck-solver binary<br/>Rust, on postflop-solver"]
        pack["solver/pack/<br/>committed solve pack"]
    end

    browser -->|"pages"| next
    browser -->|"/api/* rewrite"| api
    browser -->|"sign-in"| auth
    browser -->|"RLS-secured reads"| pg
    browser -->|"live updates"| rt
    api -->|"all writes, pooled"| pg
    api -->|"verify JWT"| auth
    rt --- pg
    api -.->|"coach: server-side,<br/>only if ENGINE_URL is set"| engine

    queue -->|"lease one solve"| workers
    workers -->|"one solve per job"| rootev
    rootev --> evout
    playbin -->|"run-all.sh, then publish.sh"| pack
    pack -->|"read to grade /play"| api
    pack -->|"synced to public/solves/"| next
```

**Alternate deployment target, with observability and the load test.**
This is what the [load-test numbers](#api-load-test-21) were measured on.

```mermaid
flowchart LR
    k6["k6 load test"]

    subgraph kube["Kubernetes, run on local k3d"]
        ingress["Traefik Ingress"]
        webk["web Deployment"]
        apik["api Deployment<br/>/api/metrics"]
        hpa["HPA, CPU-based"]
        pgk[("Throwaway Postgres<br/>local overlay")]
        prom["Prometheus"]
        ksm["kube-state-metrics"]
        grafana["Grafana<br/>PotLuck API dashboard"]
    end

    k6 -->|"drives"| ingress
    ingress -->|"pages"| webk
    ingress -->|"/api/*"| apik
    hpa -->|"scales"| webk
    hpa -->|"scales"| apik
    apik --> pgk
    prom -->|"scrapes"| apik
    prom -->|"scrapes"| ksm
    grafana -->|"queries"| prom
```

How the pieces divide the work:

- **Vercel is production.** `main` auto-deploys the Next.js app and the
  FastAPI function there.
- **Writes go through FastAPI, and reads may go direct.** The browser reads
  RLS-secured rows straight from Supabase (leaderboards, profiles, history).
  Anything that awards XP, grades a decision or changes a ledger is a FastAPI
  route. The home-game tables have member-`SELECT`-only RLS policies, so the
  API is the only write path to them.
- **There are no WebSockets on Vercel Python**, so live features (the
  leaderboard, live game sessions) use Supabase Realtime from the browser.
- **The solve pack lives in `solver/pack/`, not `public/`.** Vercel strips
  `public/` from the Python function bundle, so the API reads the committed
  pack. `scripts/sync-solve-pack.mjs` copies it into `public/solves/`
  (git-ignored) at build and dev time for the browser.
- **Kubernetes is an alternate target, not production**
  ([`deploy/k8s/`](deploy/k8s/EXPLAINER.md)). It has the same two images
  (`docker/*.Dockerfile`), a Traefik Ingress, and HPAs on CPU. It has run on
  a local k3d cluster only. The cloud overlay renders and validates in CI but
  has never been applied to a cluster.
- **Observability is code** ([`deploy/observability/`](deploy/observability/README.md)).
  `/api/metrics` (`api/metrics.py`) serves Prometheus metrics recorded by
  `api/observability.py`. It returns 404 unless `METRICS_TOKEN` is set, and is
  off on Vercel. Metric names are frozen in
  [`infra/metrics-contract.md`](infra/metrics-contract.md). Prometheus rules,
  alerts and the Grafana dashboard are all provisioned from files.
- **The solver job queue** ([`infra/jobqueue/`](infra/jobqueue/EXPLAINER.md))
  runs the offline precompute. One job is one `root-ev` solve of one
  (subgame, flop). Workers claim jobs with leases and heartbeats
  (`SELECT … FOR UPDATE SKIP LOCKED`), validate each output before it counts,
  and retry or dead-letter failures. It uses its own Postgres and refuses a
  Supabase connection string.
- **The API surface is the code.** The routers in `api/*.py` are the only
  source of truth for endpoints. There is deliberately no hand-maintained
  route list.

### Why a decision was good or bad

Every solver-graded `/play` decision is explained in plain words, during the hand, after
it and in hand history. The text is written by code
([`lib/play/reason.ts`](lib/play/reason.ts)), not by a model: it compares the
price of a call with how often the hand wins, names the hand from the
evaluator, and says so when the solver disagrees with the simple reason.

### The model-written coach (retired from the UI)

Before 2026-12-27 a small language model wrote these notes. They restated the
verdict, so the screens no longer use them. The API is still in the repo, with
no caller. The model was also tested as a way to simplify the new explanations
and [was not reliable enough](scripts/coach-eval/results/2026-12-27-simplify-reasons.md).
How it worked:

- **Calls are server-side only.** FastAPI calls a separately developed local
  inference engine ([`api/coach/engine.py`](api/coach/engine.py)). The browser
  never sees the engine's address or key.
- **Numbers are grounded.** Every number in a reply must be one of the
  decision's stored facts, and the reply must not contradict the verdict.
  Otherwise one retry runs, then a deterministic template built from the
  facts is used ([`api/coach/grounding.py`](api/coach/grounding.py)).
- **The coach is hidden when the engine is unavailable.** If the engine is not
  configured, is down or is too slow, the coach does not appear. Production
  on Vercel has no `ENGINE_URL` today, so the coach is off there.
- **Model text is labelled "AI-written"** ([`lib/play/coach.ts`](lib/play/coach.ts)).
- **Local only so far.** The engine runs on a development machine, the
  cache table (migration 0017) is applied to the local stack only, and
  hosting is undecided. The end-to-end check, with the engine up, stopped,
  restarted and unconfigured, is
  [`scripts/coach-e2e/`](scripts/coach-e2e/README.md); its 2026-12-25 run
  passed all 64 checks
  ([report](scripts/coach-e2e/results/2026-12-25/report.md)).
- **Measured on real decisions.**
  - **Prompt v1** was measured on 30 decisions in
    [#61](https://github.com/crey16/PotLuck/issues/61)
    ([report](scripts/coach-eval/results/2026-12-25.md)). It was grounded on
    the first try 96.7% live and 93.3% in review, but a blind rubric scored
    only 58% of its texts faithful to the facts and 42% free of invented
    reasons.
  - **Prompt v2** ([#78](https://github.com/crey16/PotLuck/issues/78), now
    live) was measured against v1 on a fresh 30-decision holdout that #61
    never saw ([report](scripts/coach-eval/results/2026-12-25-prompt-v2.md)).
    Grounded after the retry: 96.7% → 100%. Template fallback: 3.3% → 0%.
    Rubric faithful: 50% → 87%; free of invented reasons: 30% → 90%; clear:
    38% → 65%. Server p95: 1.82 → 1.45 s live, 2.97 → 1.55 s review.
  - **Still wrong sometimes:** v2 occasionally says the player checked when
    they bet, or pads a correct play with a made-up reason such as pot odds.

The whole coach in plain English: [`api/coach/EXPLAINER.md`](api/coach/EXPLAINER.md).

## Measured results

Every number below links to the committed file it comes from. Read each one
with the caveats in that file.

### Solver (single machine: Apple M4 Pro, 12 cores, 48 GB)

| What | Result | Source |
|---|---|---|
| Threads inside one solve, 1 → 2 → 4 | 75.67 s → 37.37 s → 19.09 s mean, **2.03× / 3.96×** | [PROFILING.md §4a](solver/PROFILING.md#4a-end-to-end-root-ev-to-convergence-fixture-input-5-runs-per-row) |
| 12 threads, wider input | **8.1×**, output byte-identical to 1 thread | [PROFILING.md §4b](solver/PROFILING.md#4b-a-wider-input-one-run-each-determinism-check) |
| Production-shaped solve, 100 flops × 100% ranges | **median 125 s per flop** (30–347 s) | [PROFILING.md §4c](solver/PROFILING.md#4c-production-shaped-runtimes-from-the-completed-m87f-batch-default-threads) |
| Where the time goes | **66.1%** of single-thread busy time is postflop-solver's terminal evaluation | [PROFILING.md §5](solver/PROFILING.md#5-profile-findings) |

Most of the speed is the engine's own: postflop-solver already parallelises
each solve with rayon.

**Concurrency across flops did not win.** The #4 work asked whether
running several solves at once (workers × threads) beats one solve on all 12
cores. On an 8-flop workload, measured through the real job queue:

| Workers × threads | Median makespan | vs 1 × 12 |
|---|---:|---:|
| **1 × 12** | **96.5 s** (298.4 flops/hour) | — |
| 2 × 6 | 102.3 s | 6.0% slower |
| 3 × 4 | 104.2 s | 8.0% slower |
| 4 × 3 | 108.4 s | 12.3% slower |

Source: [PROFILING.md §8](solver/PROFILING.md#8-cross-flop-parallelism-results-2026-12-25),
quoted from the unmodified results file
[`queue-20261225T073546Z.json`](solver/benches/results/queue-20261225T073546Z.json).
One 12-thread solve beat three 4-thread solves by about 8%, so the queue's
`work` command now defaults to **1 worker using every core**. Every arm was
flagged as running under background load, so only the ordering is relied on,
not the absolute times. **Scope:** this is an 8-flop workload of small
trees. A full 100-flop production batch, and production-size solves (about
11 GiB each), were never measured, so the result does not settle those
([§8d](solver/PROFILING.md#8d-why-concurrency-lost-here)). The queue's outputs were byte-identical to solo solves at every
setting ([§8e](solver/PROFILING.md#8e-equivalence-correctness)).

### API load test (#21)

k6 against the Kubernetes deployment on a **local k3d cluster on one laptop**,
with a throwaway in-cluster Postgres, 180 s per level and 1 s think time. The
api HPA scaled **1 → 4** replicas. This is **a floor, not a capacity**: every
level passed, no breaking point was found, and these numbers must not be
quoted as production capacity.
([`loadtest/results/README.md`](loadtest/results/README.md))

| p95, client-side | 10 VUs | 25 VUs | 50 VUs | 100 VUs | Errors |
|---|---:|---:|---:|---:|---|
| `/play` decision | 24 ms | 27 ms | 29 ms | 31 ms | 0.00% at every level |
| drill answer submit | 30 ms | 35 ms | 36 ms | 37 ms | 0.00% at 10–50 VUs; 0.01% at 100 VUs (1 failed request of the scenario's 19,500) |

Sources: the headline table and per-scenario sections in
[`loadtest/results/README.md`](loadtest/results/README.md#play-play-decisions-the-heaviest-write),
and the run report
[`runs/20261225T064829Z-play/summary.md`](loadtest/results/runs/20261225T064829Z-play/summary.md).

### Play solve cache (#45)

The #21 `play` run used only 6 flops, which fit the old 6-entry solve cache.
Replaying it over all 25 flops, before and after sizing the cache to the whole
pack, `/play` decision p95 (client-side):

| VUs | Before (cache 6) | After (cache 32) |
|---|---:|---:|
| 10 | 43 ms | **27 ms** |
| 25 | 50 ms | **29 ms** |
| 100 ⚠️ | 79 ms | 31 ms |

⚠️ **The 100-VU row overstates the gap.** An unrelated load spike hit the
laptop during the "before" run's 100-VU level, which can only have made
"before" look worse. The 10- and 25-VU levels ran clean, and the conclusion
rests on them. The same spike affects the "before" run's peak HPA CPU, so that
figure isn't quoted here.

Source: [play cache: before/after (#45)](loadtest/results/README.md#play-cache-beforeafter-45),
including its caveats. Each arm is a single run, in the same environment as
#21.

## Stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4 |
| API | Python 3.13, FastAPI, psycopg 3 (pooled), PyJWT, prometheus-client |
| Data and auth | Supabase Postgres with RLS, Supabase Auth, Supabase Realtime |
| Hosting | Vercel (Next.js plus FastAPI as a Python function); `main` auto-deploys |
| Offline solving | Rust crate on `postflop-solver`, a Python job queue, TypeScript preflop and push/fold tooling |
| Alternate deploy | Docker images, Kubernetes via kustomize (Traefik, HPA), Prometheus, Grafana, k6 |
| CI | GitHub Actions: web, api, solver, job queue and k8s-manifest workflows |

## Repository layout

| Path | What it holds |
|---|---|
| `app/` | Next.js routes: learn, drill, daily, placement, play, ranges, reference, friends, leaderboard, profiles, games |
| `components/` | React components grouped by feature (drill, play, learn, games, social, ranges, ui, pwa) |
| `lib/` | Client-side logic: the poker engine (`lib/poker`), drill generators, play grading and review, Supabase clients and RLS reads |
| `api/` | FastAPI app (`api/index.py`), one router per feature, the coach (`api/coach/`), and the pytest suite |
| `supabase/` | Ordered SQL migrations, seed data and SQL test fixtures |
| `solver/` | Offline solver crate, flop sampling, accuracy tooling, benchmarks and the committed solve pack |
| `infra/` | The solver job queue (`infra/jobqueue/`) and the `/api/metrics` contract |
| `deploy/` | Kubernetes manifests (`deploy/k8s/`) and Prometheus/Grafana config (`deploy/observability/`) |
| `loadtest/` | k6 scenarios, the measurement harness and committed results |
| `scripts/` | Build helpers, the local Supabase stack (`scripts/localdb/`), the coach evaluation (`scripts/coach-eval/`), the coach end-to-end run (`scripts/coach-e2e/`) and the home-game importer |
| `public/` | Static assets, PWA icons and the service worker |
| `docker/` | `api.Dockerfile` and `web.Dockerfile` |
| `.github/` | CI workflows |
| `.githooks/` | A `commit-msg` hook |

## Running locally

Requires Node 22, Python 3.13, Docker Desktop and the Supabase CLI.

**Local development never touches production.** Use the local Supabase stack:

```sh
npm ci
python3 -m venv .venv && .venv/bin/pip install -r api/requirements.txt
npm run localdb:up   # Supabase in Docker: every migration, seed data, two test users
npm run dev:local    # Next.js on http://localhost:3100, API on :8011
```

Sign in as `player1@potluck.local` or `player2@potluck.local`. The passwords
are in `.env.localdev.users`. Every `scripts/localdb` script checks its
targets and refuses a production host before it makes any network call.
`npm run localdb:reset` wipes the local database back to migrations and seed,
and `npm run localdb:down` stops the stack. Details are in
[`scripts/localdb/README.md`](scripts/localdb/README.md).

**The retired coach API, optionally.** Start the owner's inference engine from its own
checkout, then export the two variables for one `dev:local` run. They never
go in `.env.localdev`: `dev.sh` refuses to start if they are there.

```sh
# in ~/code/inference-engine
ENGINE_API_KEY=<key> ./build/engine serve models/smollm2-1.7b-instruct-q8 --port 8090 --api-key-env ENGINE_API_KEY
# in PotLuck
ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY=<key> npm run dev:local
```

See [`api/coach/EXPLAINER.md`](api/coach/EXPLAINER.md) and
[`scripts/coach-e2e/README.md`](scripts/coach-e2e/README.md).

**Against a real Supabase project.** Copy `.env.example` to `.env.local`, fill
it in and run `npm run dev:all` (Next.js and uvicorn together). If
`.env.local` points at production, this writes production rows. The
variables in `.env.example`:

- `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`: browser-safe, because RLS protects the data
- `SUPABASE_SERVICE_ROLE_KEY`: **server only**. It bypasses RLS and never goes in the browser bundle
- `DATABASE_URL`: the pooler connection string the API uses at request time
- `DIRECT_URL`: the direct connection, for migrations only
- `NEXT_PUBLIC_SITE_URL`, `CONTENT_VERSION`

Optional: `METRICS_TOKEN` (not in `.env.example`) enables `/api/metrics`.
The coach's variables are in `.env.example`, commented out, all server only:

- `ENGINE_URL`: the inference engine, e.g. `http://127.0.0.1:8090`. Unset
  means the coach is hidden, which is production today
- `ENGINE_API_KEY`: the engine's Bearer key, never logged
- `ENGINE_MODEL`: optional cache label (default `smollm2-1.7b-instruct-q8`);
  change it when the model changes

Two local traps worth knowing:

- In development, `next.config.ts` proxies `/api/*` to uvicorn on
  **`API_PORT`** (default 8000). If something else holds 8000, the proxy
  silently talks to it. Run `API_PORT=8011 npm run dev:all` to move both
  sides.
- If every API request returns 401, Python probably cannot verify TLS when
  fetching the Supabase JWKS. Point `SSL_CERT_FILE` at a CA bundle.

**Container path.** `compose.yaml` builds the Next.js standalone server and
the API service. The web container proxies `/api/*` to the API by service
name:

```sh
docker compose --env-file .env.local build
docker compose --env-file .env.local up -d   # http://localhost:3000
```

`--env-file` matters at build time, because `NEXT_PUBLIC_*` values are inlined
into the browser bundle. Server-only secrets reach the containers at runtime
only. This uses the same `.env.local`, so the same production warning applies.

## Testing

```sh
npm test                                   # the whole TypeScript suite (node:test via tsx)
npx tsx --test lib/poker/*.test.ts         # the poker-engine regression suite
.venv/bin/python -m pytest api -q          # API tests; no database or secrets needed
.venv/bin/python -m pytest infra/jobqueue -q   # job queue; Postgres cases skip without JOBQUEUE_TEST_DSN
(cd solver && cargo test --locked)         # compiles the offline solver crate
npm run test:localdb                       # local-stack guard and migration tests; no Docker needed
npm run test:coach-e2e                     # the coach E2E's guards and helpers; no Docker, engine or browser
```

The coach's tests need no engine: they run against a fake one
(`api/coach/testing.py`). The coach end-to-end run
([`scripts/coach-e2e/`](scripts/coach-e2e/README.md)) needs the real engine,
Docker and Chrome, so it is run by hand and is not in CI.

GitHub Actions workflows:

- `ci.yml`, on every pull request and push to `main`: web (`npm test`,
  `npm run lint`, `npm run build`), api (pytest) and solver (`cargo test`,
  plus compiling the benchmarks). The solver crate
  has no Rust unit tests yet, so that job is a compile check against
  `Cargo.lock`.
- `jobqueue.yml`, when `infra/jobqueue/` changes: the job-queue tests,
  including against a real Postgres.
- `k8s.yml`, when `deploy/k8s/` changes: renders and validates the
  Kubernetes manifests.

`loadtest.yml` runs only on manual dispatch.

## Correctness rules worth knowing

Poker math fails quietly: a wrong answer usually looks plausible. The code and
tests enforce these rules:

- **One betting convention.** `pot` is the total pot after villain's bet, and
  `call` is what it costs you. Functions that take the pot before the bet say
  `potBefore` in their name.
- **Out counts come from the evaluator, never a table.** A "nine-out flush
  draw" is wrong whenever a card that pairs the board gives villain a full
  house, and a hand made by the board alone is nobody's out.
- **The ×4 rule overstates above eight outs** because it double-counts
  runouts that hit on both cards, so the engine uses a corrected version. In
  the beginner outs drill, a spot is only dealt if the named draw has exactly
  the out count its label implies.
- **Preflop charts are labelled as approximations.** They are solver-shaped
  reference ranges, not solver output.
- **Unknown EV is not zero.** A decision with no EV to grade against is left
  out of the score, never scored as perfect. The app never derives an absolute
  action EV from the EV losses the pack actually exports.
- **Measurement noise is subtracted before grading.** Preflop solver EVs are
  indexed by the 169 hand classes, not by combo, and each carries a measured
  standard error that grading subtracts from the loss.
- **Push/fold is chip EV, not ICM**, and every surface that shows it says so.

The `lib/poker` tests encode bugs that were found and fixed. If one fails,
the engine is wrong, not the test.

## Credits

- **The solving engine is
  [b-inary/postflop-solver](https://github.com/b-inary/postflop-solver),
  licensed AGPL-3.0.** `solver/Cargo.toml` pulls it, unmodified, as a git
  dependency with `rayon` on, pinned to one commit by `Cargo.lock`. The solver
  binaries run offline on a development machine and never ship to
  production. What ships is their
  exported data: the committed solve pack in `solver/pack/`.
- **The coach's inference engine is the repository owner's own,
  separately developed project.** It lives in its own repository, has no
  poker logic, and PotLuck only calls it over HTTP. It is not part of this
  repository and does not ship to production.
- **Everything else was built by AI coding agents** under the repository
  owner's direction and reviewed through CI. That covers the web app, the
  API, the database schema, the solver glue, the job queue and its
  parallelism, the Kubernetes and observability config, the load test, the
  coach and this README. The owner set the requirements, directed the work
  and reviews the changes. None of it was hand-written by the owner.
