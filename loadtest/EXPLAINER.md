# The PotLuck load test — a plain-English explainer

Issue #21. This folder measures how much traffic the PotLuck API survives
before it gets slow or starts failing. It was **built with AI coding
agents**, like the rest of this repo; nobody hand-wrote it. `README.md` is the
reference (every knob and file); this file explains the ideas.

> **Status: no headline number yet.** The harness, the local-cluster wiring
> and the guards are built and tested, but the measured run has **not** been
> done: the session that built this ran on a laptop that was on battery,
> fell to 10%, and kept entering system sleep, which would have torn every
> measurement. The cluster was torn down instead. `results/runs/` is empty
> on purpose. Nothing below is a measurement.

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
count and CPU (Grafana's Kubernetes row from #20, or `kubectl get hpa -w`).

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
  the first attempt).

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

`load_solve` caches only 6 solve files per process. The plan was to run
`play` twice — fixture over 6 flops (`node fixtures/build-play-fixture.mjs`)
vs all 25 (`--flops 25`) — and compare decision p95, as evidence for #45.
**Not measured in this session**, for the reason at the top.

## How to re-run (laptop, on AC power)

```sh
# 0. Build and load the api image (see deploy/k8s/EXPLAINER.md for why --platform)
docker build -f docker/api.Dockerfile -t potluck-api:k8s-local .
k3d cluster create potluck --image rancher/k3s:v1.35.5-k3s1 -p "8088:80@loadbalancer" --wait
docker save --platform linux/arm64 potluck-api:k8s-local -o /tmp/api.tar
k3d image import /tmp/api.tar -c potluck

# 1. The app, load-test variant (issuer + SUPABASE_URL, no web tier)
deploy/k8s/overlays/local/create-secrets.sh
kubectl -n potluck create configmap loadtest-jwks --from-literal=jwks.json='{"keys":[]}'
kubectl apply -k loadtest/k8s
kubectl -n potluck rollout status deploy/api

# 2. Observability (#20)
deploy/observability/k8s/create-secrets.sh && kubectl apply -k deploy/observability
kubectl -n potluck port-forward svc/grafana 13001:3000 &   # rate window → 1m

# 3. Schema + synthetic accounts + tokens (throwaway DB only)
loadtest/k8s/seed.sh
node loadtest/tokens/mint-local.mjs --count 200

# 4. Ramp until a threshold breaks (k6 exits 99 when one does — expected)
BASE_URL=http://localhost:8088 LEVELS=5,10,20,40,80 STEP_S=180 GAP_S=30 \
  LABEL="laptop k3d, api HPA 1-4" loadtest/run.sh health
BASE_URL=http://localhost:8088 TOKENS_FILE=$PWD/loadtest/tokens/tokens.json \
  LEVELS=10,25,50,100,200 STEP_S=180 GAP_S=30 LABEL="laptop k3d, api HPA 1-4" \
  loadtest/run.sh drill          # then play, dashboard
kubectl -n potluck get hpa -w    # in another terminal: replicas over time

# 5. Tear down
k3d cluster delete potluck && docker image rm potluck-api:k8s-local
```

Add higher levels until a step fails; the headline is the last step that
passes. Commit `results/runs/<stamp>-<scenario>/` with the machine's CPU/RAM,
Docker's VM size and power state in `LABEL`.
