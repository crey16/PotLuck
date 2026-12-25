# PotLuck load test (#21)

k6 scenarios that step the FastAPI tier through increasing concurrency, plus a
script that turns the result into a table and a p50/p95/p99 plot. The goal is
the headline "**X concurrent users at Y ms p95**" — measured on the Kubernetes
deployment (#7) in a **local k3d cluster**, against its throwaway in-cluster
Postgres and a stand-in token issuer. No Supabase project is involved; a
separate test project (`tokens/provision.mjs`) is only for a cloud run.

> **Production is never a target.** Not `potluck-poker.vercel.app`, not the
> old `hcwk-wizard` URL, not the free-tier Supabase project behind them — not
> at "trivial" load, not once it is unpaused. It pauses on inactivity, has the
> smallest connection limits and holds real users' data. The scripts refuse the
> production hosts with no override (see [Guards](#guards)).

**Status (2026-12-25): measured.** On the local k3d cluster, `drill` held
**100 concurrent users at 38 ms p95, 0.01% errors** (THINK_S=1), with the api
HPA scaling 1→4. No level broke a threshold, so that is a floor, not a
capacity. Tables, plots and caveats: [`results/README.md`](results/README.md).

## Layout

| Path | What |
|---|---|
| `scenarios/health.js` | Unauthenticated baseline, `GET /api/health` (`HEALTH_DB=1` → `?db=1`) |
| `scenarios/drill.js` | Drill answer submit, `POST /api/progress/attempts` (+ periodic `GET /api/progress/drill-state`) |
| `scenarios/play.js` | `/play` flow: session → hand → ~4 decisions → complete |
| `scenarios/dashboard.js` | Signed-in **API** read mix (read its caveat below before quoting it) |
| `lib/config.js` | Target guard hook, stepped load profile, thresholds — all env-driven |
| `lib/guard.js` | The target rule itself (pure; `node --test lib/guard.test.mjs`) |
| `lib/auth.js` | Token pool, per-VU account assignment, setup-time auth probe |
| `fixtures/build-play-fixture.mjs` | Builds `fixtures/play-hands.json` — server-valid decision paths |
| `tokens/provision.mjs` | Creates test accounts / mints access tokens on a **test** Supabase project |
| `tokens/mint-local.mjs` | Local k3d only: stand-in issuer key, synthetic accounts in the throwaway DB, tokens |
| `k8s/` | Local k3d only: load-test variant of `deploy/k8s/overlays/local` (stand-in JWKS issuer, no web tier) and `seed.sh` (schema + seed content into the throwaway Postgres) |
| `results/report.mjs` | `--summary-export` JSON → markdown table + SVG plot (+ a replicas column when `hpa.tsv`/`prometheus.json` sit next to it) |
| `results/prom-export.mjs` | Saves the run window's Prometheus series (`prometheus.json`, `replicas.svg`) before teardown — localhost Prometheus only |
| `results/windows.mjs` | Level-window math and replica bucketing shared by the two above |
| `hpa-log.sh` | Timestamped TSV of the api HPA every 5s (`kubectl get hpa -w` has no timestamps) |
| `run.sh` | Runs a scenario, writes summary + metadata, renders the report |
| `measure.sh` | Local k3d: the whole measured window (or `--dry`) as one command |

Tests: `node --test loadtest/lib/guard.test.mjs loadtest/results/*.test.mjs loadtest/hpa-log.test.mjs`.

`results/verdict.mjs` decides whether a run is valid (exit 99 is fine only in a measured run; any 401/409 invalidates it); `measure.sh` calls it per scenario and keeps k6's console in `<run>/k6.log`.

No npm dependencies. You need [k6](https://grafana.com/docs/k6/latest/set-up/install-k6/)
(`brew install k6`, or the `grafana/k6` Docker image) and Node ≥ 18.

## What each scenario represents — and what it doesn't

The API is not the whole app. Most signed-in **reads** never touch FastAPI:
the home dashboard is a Next.js server render that reads Supabase REST directly
with the user's JWT (`lib/drill/serverStats.ts`, `lib/learn/server.ts`,
`lib/placement/server.ts`), and friends, leaderboards and games read Supabase
from the browser (`lib/social/queries.ts`, `lib/games/queries.ts`, Realtime).
**An API load test exercises none of that.** It measures the FastAPI pods, the
psycopg pool, the Supavisor pooler and Postgres under the API's own writes and
reads. Loading the dashboard for real is a different harness — authenticated
page loads against the `web` service with Supabase session cookies, which
loads Next SSR and Supabase PostgREST — and is out of scope here.

| Scenario | Represents | Does not represent |
|---|---|---|
| **health** | The floor: routing, middleware, JSON, network/Ingress path. No auth, no DB. With `HEALTH_DB=1`, one `SELECT 1` through the pool — isolates the pool/pooler ceiling. | Any user work. |
| **drill** | The hottest write: one answered drill question. JWT verify, `for update` on the profile, insert `attempts`, upsert `skill_stats` and `user_daily_activity`, update `profiles`. Every 10th iteration also reloads drill state, like opening `/drill`. | Question generation (browser-side), the XP/leaderboard fan-out (Supabase Realtime), grading (the client's `is_correct` is trusted; the payload is representative, not a real question). |
| **play** | A player on `/play`, through the same endpoints `lib/play/api.ts` calls, in order. The decision is the heaviest write in the API: profile → session → hand locks, Python grading from the solve pack, attempt + XP + decision + per-action rows. | Downloading the solve pack (static, web tier/CDN), rendering, replays (never sent to the server), stopping points other than river, history/review reads. |
| **dashboard** | The authenticated GETs the browser sends **to the API** on read-heavy pages: drill-state, daily, recommendations, play history, content version. | The actual `/` dashboard, friends, leaderboard, games — all Supabase-direct (above). Do not call this number "dashboard latency". |

**play is stateful.** A decision is accepted only if it is the next node on
that hand's solve branch (`api/play_solver.py::next_node_or_end`), otherwise
409. The browser knows the branch from the pack it downloads; the load test
uses `fixtures/play-hands.json`, which `build-play-fixture.mjs` derives from
`solver/pack/srp-btn-bb/` by the same walk (preflop non-fold action, then
solver-frequency-weighted actions to a terminal node). The fixture records the
pack's `content_hash`, and `play.js` refuses to start if `GET /api/play/pack`
reports a different one. Rebuild after any pack change:

```sh
node loadtest/fixtures/build-play-fixture.mjs            # play-hands.json: 6 flops × 20 hands (default)
node loadtest/fixtures/build-play-fixture.mjs --flops 25 --out loadtest/fixtures/play-hands-25.json
```

Two fixtures are committed, and `fixtures/play-fixture.test.mjs` fails if
either is stale against the pack:

- **`play-hands-25.json`** (all 25 flops) is the realistic load. Use it with
  `PLAY_FIXTURE=../fixtures/play-hands-25.json` (the path is relative to
  `scenarios/`).
- **`play-hands.json`** (6 flops, the default) stays as a warm-cache control.
  It dates from when `load_solve` cached only 6 solve files; #45 sized the
  cache to hold the whole pack.

`run.sh` records the fixture in `summary.meta.json` (`play_fixture`, `null`
for the default) and the report prints it in the header line.

**Writes pile up.** drill and play insert rows and grant XP on the test
accounts. That is fine on a throwaway project and one more reason it must
never be production.

## Load profile and thresholds

The knee is found by **steps**, not one aggregate. Each level in `LEVELS` runs
as its own k6 scenario (`c5`, `c10`, …) back to back; k6 tags every sample
with its scenario, and `lib/config.js` declares a threshold per level, which is
what makes k6 export per-level submetrics. One `--summary-export` therefore
holds p50/p95/p99 and error rate for every level, and the report marks the
first level that breaks a threshold.

| Env | Default | Meaning |
|---|---|---|
| `BASE_URL` | — (required) | API origin under test, e.g. `http://localhost:8813` |
| `PROFILE` | `vus` | `vus`: closed model, LEVELS = concurrent users (the headline). `rate`: open model, LEVELS = iterations/s (`constant-arrival-rate`; arrivals don't slow when the server does, so queueing shows) |
| `LEVELS` | `5,10,20,40` | Concurrency levels, ≥3 for the acceptance criterion |
| `STEP_S` / `GAP_S` | `60` / `5` | Seconds per level / pause between levels |
| `THINK_S` | `1` | Think time between a user's actions (vus profile only) |
| `P95_MS` / `P99_MS` | `500` / off | Latency thresholds, per level and per primary endpoint |
| `ERROR_RATE` | `0.01` | Max share of failed requests, per level |
| `MAX_VUS` | `4 × top level` | VU cap for the rate profile |
| `TOKENS_FILE` / `TOKEN` | — | Authenticated scenarios, see below |
| `LABEL` | — | Free text stamped on the report and the plot |

Thresholds never abort (the run must go past the knee). k6 exits **99** when
any is breached; that is the expected outcome of a knee-finding run.
`THINK_S` matters to the headline: 40 VUs with 1s think time is ~40 users
clicking at human pace, not 40 requests in flight. Report it with the number.

## Running

```sh
# One scenario, recorded and reported:
BASE_URL=http://localhost:8813 LEVELS=5,10,20 STEP_S=60 loadtest/run.sh health
# → loadtest/results/runs/<stamp>-health/{summary.json,summary.meta.json,summary.md,*.svg}

# Smoke runs go to the git-ignored scratch dir:
OUT_DIR=loadtest/results/scratch/smoke LABEL="smoke, not a measurement" \
  BASE_URL=http://localhost:8813 LEVELS=1,3,5 STEP_S=20 loadtest/run.sh health

# Or call k6 directly and report afterwards:
k6 run -e BASE_URL=... --summary-export out.json loadtest/scenarios/drill.js
node loadtest/results/report.mjs out.json   # RPS needs out.meta.json (run.sh writes it)
```

### Against local compose (#5)

`compose.yaml` (PR #27) has **no local database**: the api container reads
`DATABASE_URL` and `SUPABASE_URL` from `--env-file .env.local`, and this
repo's `.env.local` is **production**. Never start compose for a load test
with it. Use a separate env file for the test project:

```sh
# test.env lives OUTSIDE the repo: DATABASE_URL (test project pooler),
# SUPABASE_URL, NEXT_PUBLIC_SUPABASE_URL, NEXT_PUBLIC_SUPABASE_ANON_KEY — all the TEST project.
API_HOST_PORT=8800 docker compose --env-file ~/potluck-loadtest/test.env up --build -d api
BASE_URL=http://localhost:8800 TOKENS_FILE=$PWD/loadtest/tokens/tokens.json loadtest/run.sh drill
```

There is a built-in interlock for the authenticated scenarios: setup() probes
the API with the first token, and the API only accepts tokens from the project
its own `SUPABASE_URL` names. Test-project tokens against a prod-configured API
abort with a 401 before any load. **health is unauthenticated and has no such
interlock**, and `HEALTH_DB=1` queries whatever `DATABASE_URL` the API has.

A laptop run measures the laptop (and the shared host), not the service. Use
it to check the harness, never for the headline.

### Against the local k3d cluster (#7, #20)

No Supabase at all: `k8s/` points the api at a stand-in JWKS issuer and
`tokens/mint-local.mjs` signs tokens it will verify; `k8s/seed.sh` builds the
schema in the throwaway in-cluster Postgres. Once the cluster is up and seeded
(`EXPLAINER.md`, "How to re-run", steps 0–3), one command does the rest:

```sh
loadtest/measure.sh --dry    # 1-VU smoke test → results/scratch/dry-*   (~2 min)
loadtest/measure.sh          # 10/25/50/100 VUs → results/runs/<stamp>-* (~55 min, AC power only)
```

### Against a cloud cluster (#7)

Per `deploy/k8s/DESIGN.md`: route `/api` straight to the `api` Service
(option A) and load **that** origin, so web's CPU and Next's proxy timeouts are
not in the measurement. Run k6 from a machine close to the cluster (same
region), not across a home connection, or the network is the knee.

```sh
node loadtest/tokens/provision.mjs tokens --count 100     # ≥ peak VUs, minutes before the run
BASE_URL=https://api.<loadtest-host> TOKENS_FILE=$PWD/loadtest/tokens/tokens.json \
  LEVELS=10,25,50,100,200 STEP_S=180 GAP_S=30 LABEL="cluster, api HPA 1-N" \
  loadtest/run.sh drill
```

Use steps of ≥ 3 minutes on the cluster: the HPA's sync loop and pod start
mean a 60s step ends before scale-out shows. Watch the HPA in another terminal
(`kubectl -n potluck get hpa -w`) — "HPA scaling visible during the run" is an
acceptance criterion, and the replica count belongs next to each level in the
write-up. Remember DESIGN.md §5: each api pod holds `1 × 2` pooler connections
and only ~15 backend transactions run at once on a small compute, so expect the
knee to be the pool, not CPU, and expect scale-out past it to add queueing.

## Test accounts and tokens

The API verifies a real Supabase access token against
`${SUPABASE_URL}/auth/v1/.well-known/jwks.json` (`api/deps.py`). There is no
test bypass and there must not be one. So the load test needs real accounts on
a **separate Supabase project** — the one the cluster's api is configured with.

*This section is for compose or a cloud cluster.* On the local k3d cluster,
`tokens/mint-local.mjs` plays the issuer instead (see `EXPLAINER.md`, "Login on
a cluster with no Supabase") and `measure.sh` runs it for you.

1. **Create a test project** (Supabase dashboard). Apply `supabase/migrations/`
   in order (0004/0007 insert the `play_solve_packs` row; `POST
   /api/play/sessions` returns 409 if it does not match the api image's pack),
   and seed the learning content the read scenarios touch. Raise its Auth
   sign-in rate limit if you mint many tokens.
2. **Create accounts once** (needs the test project's service role key, in
   your shell only):

   ```sh
   export LOADTEST_SUPABASE_URL=https://<test-ref>.supabase.co
   export LOADTEST_SUPABASE_SERVICE_ROLE_KEY=...   # test project, never prod
   export LOADTEST_PASSWORD=...                     # from a password manager
   node loadtest/tokens/provision.mjs create --count 100
   ```

   Accounts are `loadtest-NNNN@potluck-loadtest.invalid`, confirmed via the
   admin API (no mail sent); the `on_auth_user_created` trigger creates each
   `profiles` row as `loadtest_<n>`.
3. **Mint tokens right before each run:**

   ```sh
   export LOADTEST_SUPABASE_ANON_KEY=...            # test project
   node loadtest/tokens/provision.mjs tokens --count 100
   ```

   Writes `loadtest/tokens/tokens.json` (git-ignored, mode 0600): access tokens
   only — no passwords, no refresh tokens. They expire with the project's JWT
   expiry (1h by default); k6 refuses tokens that would expire before the run
   ends.

**One VU = one account.** drill and play lock the caller's `profiles` row
(`for update`). With fewer accounts than VUs, VUs share accounts and the test
measures row-lock queueing on a handful of rows. k6 warns when the pool is
smaller than the peak VU count; provision ≥ the highest level (rate profile:
≥ `MAX_VUS`).

`provision.mjs` reads only `LOADTEST_*` variables — never
`NEXT_PUBLIC_SUPABASE_URL` — and refuses a project whose ref appears in the
repo's `.env.local` (found through the git common dir, so it works from a
worktree) or in `LOADTEST_FORBID_SUPABASE_REFS`.

## Guards

| Guard | Where | Refuses |
|---|---|---|
| Target host | `lib/guard.js`, enforced in k6's init context (`lib/config.js`) and again in `run.sh` | `potluck-poker.vercel.app`, `hcwk-wizard.vercel.app` — **no override**. Any other `*.vercel.app` unless `LOADTEST_ALLOW_VERCEL_HOST=<that exact host>` (a preview inherits production's env, i.e. production's database, unless someone changed it). **Any Supabase host** (`*.supabase.co`, `*.supabase.com`, `*.supabase.in`) — **no override**. Hosts with percent-encoding, empty labels or other non-hostname characters. Hosts in `LOADTEST_EXTRA_FORBIDDEN_HOSTS`. |
| Token issuer | `lib/auth.js` setup | Tokens whose `iss` names a ref in `LOADTEST_FORBID_SUPABASE_REFS` |
| Token project | `tokens/provision.mjs` | Minting against the project `.env.local` names |
| Token validity | `lib/auth.js` setup | No tokens, non-JWT, expiring mid-run, or rejected by the API (401/403 on the probe) — abort before any load |
| Pack drift | `play.js` setup | Fixture `content_hash` ≠ the API's pack |
| Invalid run | `lib/config.js` counter `loadtest_invalid_responses` (threshold `count==0`) + `results/verdict.mjs`, run by `measure.sh` | A 401 (token) or play 409 (fixture) mid-run: the run is marked invalid even when k6's exit 99 would otherwise read as "past the knee" |
| Local only | `measure.sh` | Non-local kube context, an api not wired to the in-cluster postgres + stand-in issuer, a `BASE_URL` other than `http://localhost`/`127.0.0.1`, battery power (measured runs) |

A refused run exits non-zero having sent **no** requests (the guard runs in the
init context, before setup()).

## Reading results server-side (#10, #20)

k6 measures from the client: network, TLS, Ingress and the app. #10's
`/api/metrics` histogram measures inside the API middleware. Run both and
compare — a gap is time outside the app. The report prints the run window
(from `summary.meta.json`) and these queries; set Grafana's range to the window:

```promql
histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
histogram_quantile(0.95, sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
(sum(rate(potluck_http_requests_total{status_class="5xx"}[1m])) or vector(0)) / sum(rate(potluck_http_requests_total[1m]))
sum by (pod) (potluck_http_requests_in_progress)          # queueing on the pool shows here before CPU moves
kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="api"}
```

Use `[1m]` windows only with a ≤15s scrape interval (≥4× the interval). A
4xx spike in a load test almost always means the test is wrong (expired
tokens, a stale play fixture), not the service.

## Before real numbers

On the local k3d cluster (the target for #21):

1. **On AC power, in a quiet window.** `measure.sh` refuses battery for a
   measured run and holds `caffeinate` while it runs. Other containers in the
   Docker VM are recorded in `environment.md`; stopping them is the owner's call.
2. **Cluster up, seeded, observed:** `EXPLAINER.md` "How to re-run", steps 0–3.
   `measure.sh --dry` passing is the go signal.
3. **`loadtest/measure.sh`**: re-mints one account per VU, then for `health`,
   `drill` and `play`: warm-up, HPA back to 1 replica, 10/25/50/100 VUs ×
   180s with `hpa.tsv` recording, `prom-export.mjs`, report.
4. **Commit `results/runs/<stamp>-*`** (summary, meta, md, SVGs, `hpa.tsv`,
   `prometheus.json`, `replicas.svg`, `environment.md`) and write
   `results/README.md` with the headline and the caveats in `EXPLAINER.md`.
   Only then tear down: Prometheus is an emptyDir.

For a cloud cluster the old list still applies: #7 built, a separate Supabase
project wired to its api (note its compute size — the pooler limits are part
of the result), ≥ peak-VU accounts via `provision.mjs`, then the same levels.

`.github/workflows/loadtest.yml` (manual dispatch only) runs the same thing
from a GitHub runner; it mints tokens from repository secrets for the test
project and uploads the run directory as an artifact.
