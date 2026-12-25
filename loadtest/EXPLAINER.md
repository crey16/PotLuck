# The PotLuck load test — a plain-English explainer

Issue #21. This folder measures how much traffic the PotLuck API survives
before it gets slow or starts failing. It was **built with AI coding
agents**, like the rest of this repo; nobody hand-wrote it. `README.md` is the
reference (every knob and file); this file explains the ideas.

> **Status (2026-12-25): measured, once, on a laptop.** `drill` held 100
> concurrent users at 38 ms p95 with 0.01% errors (1 request in 19,500), and
> `play`'s decisions 100 users at 31 ms p95, while the HPA scaled 1→4. No
> level broke a threshold, so the knee was **not** found: read it as "at
> least 100 users on this laptop", never as production capacity. Everything,
> with caveats: [`results/README.md`](results/README.md).

## What each scenario simulates, and why

| Scenario | A user who… | Why it is in the test |
|---|---|---|
| `health` | (nobody) hits `GET /api/health` | The floor: routing, Ingress and JSON with no login and no database. Anything the other scenarios lose beyond this is the app's own cost. `HEALTH_DB=1` adds one `SELECT 1`, which isolates the database pool. |
| `drill` | answers drill questions, one every `THINK_S` seconds, reopening the drill page every 10th answer | The hottest write in the product: verify the login token, lock the player's profile row, insert the attempt, update skill stats, daily activity and XP. |
| `play` | plays BTN-vs-BB hands on `/play`: start a session, deal a hand, make ~4 decisions, finish the hand | The heaviest write: three row locks, grading in Python from the solve pack, and several inserts per decision. It replays real solver branches from `fixtures/play-hands.json`, because the server rejects a decision that is not the next node on the hand. |
| `dashboard` | opens read-heavy pages: drill state, daily, recommendations, play history | The authenticated **API** reads. **It is not the real home dashboard**, which reads Supabase directly from Next.js and the browser and never touches this API. Never quote it as "dashboard latency". |

**One simulated user = one account.** drill and play lock the user's own
profile row, so sharing accounts would measure users queueing for the same
row, not the API.

## What p95 means

Sort every request's response time from fastest to slowest. **p95** is the
time 95% of requests beat — 1 request in 20 is slower. It is the usual
headline because an average hides the slow tail users actually feel, while
p99 on a short run rests on very few requests. p50 (the median) is the
typical request.

## How to read a result

`results/report.mjs` turns k6's summary into a table with one row per
concurrency level (`c10`, `c25`, …):

- **users** — simulated users at that step, each acting, then thinking
  `THINK_S` seconds. 40 users with 1s think time is ~40 people clicking at
  human pace, not 40 requests in flight. Always quote `THINK_S` with the number.
- **p50 / p95 / p99** — as above, for the step and for the scenario's main
  request.
- **error rate** — share of requests that failed (non-2xx/3xx or no reply).
- **PASS/FAIL** — against the thresholds: p95 < `P95_MS` (default 500ms)
  and error rate < `ERROR_RATE` (default 1%).

**The headline** is the highest step that still passes: "X concurrent users
at Y ms p95, Z% errors", with the conditions next to it (machine, replica
range, think time, scenario). Next to each step, record the HPA's replica
count. `measure.sh` does this for you: `hpa-log.sh` records the HPA every
5s into `hpa.tsv`, and the report adds a **Replicas (min→max)** column — the
lowest and highest replica count seen inside each level's time window.

## What limits the number on a laptop

A laptop cluster measures the laptop, not a production deployment:

- **Everything shares one machine.** k6, Docker Desktop's VM (here 12 CPUs,
  7.75 GiB), the api pods, Postgres, Traefik, Prometheus, Grafana and any
  other containers running all compete for the same cores.
- **The api's autoscaling bounds are the local overlay's:** 1–4 pods, CPU
  request 100m, no CPU limit, scale-up at 70% of the request, 60s
  scale-down window (`deploy/k8s/overlays/local`).
- **Each api pod holds at most 2 database connections** (`api/db.py`), and
  uvicorn runs one process per pod. Expect the knee to be the pool, not CPU.
- **The database is a throwaway in-cluster Postgres** (64Mi request, 256Mi
  limit, emptyDir), not Supabase's pooler. Its limits differ from
  production's in both directions.
- **Docker Desktop's port forwarding** sits between k6 on the Mac and the
  cluster's Ingress on `localhost:8088`.
- **Power management.** A laptop on battery throttles and sleeps. Run on AC
  power, with sleep disabled, or the run is invalid (this is what stopped
  the first attempt). `measure.sh` refuses battery for a measured run and
  holds `caffeinate` for exactly as long as it runs.
- **The HPA scales on CPU only**, but the api mostly waits on the database.
  Expect it to reach 4 pods early, then latency to rise while replicas stay
  flat at 4. That plateau is the expected result, not a bug.

None of these numbers may be scaled up and quoted as production capacity.

## Login on a cluster with no Supabase

The API verifies every request's token against the JWKS at
`${SUPABASE_URL}/auth/v1/.well-known/jwks.json` (`api/deps.py`), and there
is no test bypass. The local cluster has no Supabase project, so
`k8s/` adds a **stand-in issuer**: a static file server that publishes one
public key at exactly that path, with the api's `SUPABASE_URL` pointed at it.
`tokens/mint-local.mjs` generates a fresh key pair in memory, publishes the
public half, creates synthetic accounts in the throwaway database (the
schema's own trigger creates their profiles) and signs one token per
account. The private key is never written to disk. The API still checks the
signature, audience and expiry exactly as it does in production; only the
identity provider is a stand-in. No API code changed.

## Guards (all kept, one added)

- `lib/guard.js` refuses `potluck-poker.vercel.app` and the old
  `hcwk-wizard` host with no override, other `*.vercel.app` hosts without an
  exact-host override, and — **new** — **any Supabase host**
  (`*.supabase.co`, `*.supabase.com`, `*.supabase.in`), with no override. 7
  tests in `lib/guard.test.mjs`.
- `k8s/seed.sh` and `tokens/mint-local.mjs` refuse unless `kubectl` points
  at a local cluster (`k3d-*`, `kind-*`, `docker-desktop`, `minikube`) **and**
  the api's `DATABASE_URL` names the in-cluster `postgres` Service.
- Nothing here reads `.env.local`.

## Alternatives considered

- **A real separate Supabase project** (`tokens/provision.mjs`, kept). The
  most production-like, but it needs a paid or second free project, its
  pooler limits become part of the result, and the issue asked for the
  local cluster first.
- **An auth bypass flag in the API.** Rejected: the README's rule is "no test
  bypass", and a bypass is exactly the kind of switch that ends up on in
  production.
- **A full local Supabase (`supabase start`).** ~10 containers, several GB of
  RAM inside the same Docker VM the API is being measured in.
- **Locust or JMeter instead of k6.** k6 scripts are plain JavaScript, its
  per-step thresholds give per-level percentiles in one summary, and it is a
  single binary.
- **k6 inside the cluster.** Removes Docker's port forwarding from the path
  but takes CPU from the very pods being measured. Running it on the host
  keeps load generation off the cluster's CPUs.

## Issue #45 (solve-file cache)

`load_solve` used to cache only 6 solve files per process, and the #21
fixture used exactly those 6 flops, so the #21 `play` run was all cache hits.
#45 sized the cache to hold the whole pack (`maxsize=32`, ~95 MiB per pod for
25 flops) and added what the comparison needs:

- `fixtures/play-hands-25.json`, every flop in the pack. It is the realistic
  load; the 6-flop `play-hands.json` stays as the warm-cache control.
- `run.sh` records the fixture (`play_fixture` in `summary.meta.json`, shown
  in the report header).
- `prom-export.mjs` saves `process_resident_memory_bytes` per pod, and the
  report adds a **Max RSS/pod (MiB)** column.

**Measured 2026-12-25** (`results/README.md`, "play cache: before/after"):
on all 25 flops, decision p95 at 100 VUs went from 79 ms (cache 6) to 31 ms
(cache 32), with peak HPA CPU 315% → 141% and max RSS per pod 196 MiB
(under the 256 MiB ceiling; above the 128Mi request, so the request should
move to 192Mi in a follow-up).

## Pieces added for the measured run, and why

- **`hpa-log.sh`** writes one timestamped row every 5s: replicas (current
  and desired), the HPA's own CPU reading, and ready api pods. `kubectl get
  hpa -w` prints no times, so its output can't be lined up with the levels
  afterwards. A missing value or a failed `kubectl` call writes `NA` and the
  log keeps going, so one hiccup doesn't lose the record of a 15-minute run.
- **`results/prom-export.mjs`** saves the run's Prometheus data to
  `prometheus.json` and draws `replicas.svg` (replicas over time, each level
  shaded). Prometheus keeps its data on an emptyDir, so deleting the cluster
  deletes the evidence; this must run **before** teardown. It only talks to
  `localhost`/`127.0.0.1` (the port-forward). It skips per-pod container CPU
  because #20 has no cAdvisor scrape job, so that metric doesn't exist; the
  HPA's CPU column in `hpa.tsv` is the CPU record instead.
- **The replicas column** in the report puts "HPA scaling visible during the
  run" (an acceptance criterion) into the results table itself, instead of
  asking a reader to line up a log against a plot.
- **`measure.sh`** turns the runbook's step 5 into one command, so the
  measured window is reproducible and nobody improvises at 1am. It refuses a
  non-local cluster, an api not wired to the throwaway Postgres and stand-in
  issuer, and battery power (for a measured run). It re-mints tokens at the
  start (they last 3h), waits for the HPA to drop back to 1 replica before
  each scenario so the scale-out is visible, and writes `environment.md`.
- **RPS slightly over-counts**, and the report says so. k6 lets in-flight
  requests finish for up to 10s after a level ends (`gracefulStop`), and
  those count in that level. Over a 180s step that is at most ~6%. It's
  stated in a footnote rather than silently "corrected", because the
  correction would need per-request timestamps the summary doesn't have.
- **The 5xx ratio query** has `or vector(0)` on the error side. Without it, a
  run with no errors records "no data" instead of 0%.
- **A real bug found by the dry run:** the stand-in issuer's image was a bare
  `potluck-api`, which the base overlay's image rewrite doesn't reach, so it
  resolved to `:latest` (never imported) and sat in `ImagePullBackOff`.
  `k8s/kustomization.yaml` now pins it to `:k8s-local`, and `issuer.yaml`
  sets `imagePullPolicy: IfNotPresent` explicitly.

## How to re-run (laptop, on AC power)

Run from the repo root. Steps 0–3 build the cluster; step 4 is one command.

```sh
# 0. Image + cluster. NEVER reuse potluck-api:local (compose builds may embed real values).
docker build -f docker/api.Dockerfile -t potluck-api:k8s-local .
k3d cluster create potluck --image rancher/k3s:v1.35.5-k3s1 -p "8088:80@loadbalancer" --wait
kubectl config current-context    # must print k3d-potluck
docker save --platform linux/arm64 potluck-api:k8s-local -o "$TMPDIR/api.tar"
k3d image import "$TMPDIR/api.tar" -c potluck

# 1. The app, load-test variant (api + throwaway postgres + stand-in issuer, no web)
deploy/k8s/overlays/local/create-secrets.sh
kubectl -n potluck create configmap loadtest-jwks --from-literal=jwks.json='{"keys":[]}'
kubectl apply -k loadtest/k8s
kubectl -n potluck rollout status deploy/api deploy/postgres deploy/loadtest-issuer
curl -s 'localhost:8088/api/health?db=1'          # {"status":"ok","db":"ok"}

# 2. Observability (#20). measure.sh opens the Prometheus port-forward itself.
deploy/observability/k8s/create-secrets.sh && kubectl apply -k deploy/observability
kubectl -n potluck rollout status deploy/prometheus deploy/grafana
kubectl -n potluck port-forward svc/grafana 13001:3000 >/dev/null &   # optional, to watch

# 3. Schema + seed content in the throwaway DB
loadtest/k8s/seed.sh                              # expect solve_packs=…:sha256:86901beb…

# 4. Smoke, then the measured window
loadtest/measure.sh --dry     # ~2 min, 1 VU → loadtest/results/scratch/dry-*
loadtest/measure.sh           # ~55 min: health, drill, play at 10/25/50/100 VUs × 180s
                              # → loadtest/results/runs/<stamp>-{health,drill,play}/ + <stamp>-environment.md

# 5. Tear down — only after step 4's prometheus.json files exist
k3d cluster delete potluck && docker image rm potluck-api:k8s-local
```

**Why these levels.** 10 VUs with 1s think time is ~10 drill requests a
second, enough to push one pod past the HPA's 70m CPU target, so scale-out
should show in the first level. 25 and 50 bracket the expected knee (4 pods ×
2 DB connections = 8 transactions at once). 100 is there to break a threshold
so the knee is measured, not guessed. Past ~200, k6, Docker's port forwarding
and the cluster share one laptop and the numbers measure the laptop.

**Why 3 minutes per level.** The HPA checks every ~15s, adds at most 2 pods
per 30s, and a pod takes 15–30s to become ready; a 60s level ends before
scale-out shows. The 30s gaps separate the levels in Grafana.

`k6` exits 99 when a threshold breaks, which is expected past the knee, so
`measure.sh` accepts it in a measured run and fails it in `--dry`. A run with
any 401 (expired token) or play 409 (stale fixture) mid-run is **invalid**
however k6 exited: those look exactly like "past the knee", so
`results/verdict.mjs` checks the `loadtest_invalid_responses` counter and the
run's `k6.log` separately.

Commit `results/runs/` with `results/README.md` holding the headline ("X
concurrent users at Y ms p95, Z% errors (drill, THINK_S=1)"), one table per
scenario, the plots, the environment block and these caveats: a laptop is not
the cloud; the database was a throwaway Postgres, not Supabase's pooler; auth
used a stand-in issuer; the HPA scales on CPU only; `THINK_S=1`; requests went
through Docker's port forwarding and Traefik; one window, no repeats.
