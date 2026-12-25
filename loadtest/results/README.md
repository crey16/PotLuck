# Load test results (#21)

**Headline: 100 concurrent users at 38 ms p95, 0.01% errors (drill, THINK_S=1).
No threshold broke at any level, so the knee was not reached. This is a floor,
not a capacity.**

Measured on 2026-12-25 between 06:48 and 07:35 UTC, at commit `e43f2ea`, in a
single run on a **local k3d cluster on a laptop**. The command was
`loadtest/measure.sh`; the full environment record is in
[`runs/20261225T064829Z-environment.md`](runs/20261225T064829Z-environment.md).
These numbers are local and relative. **Never scale them up or quote them as
production capacity.**

- Each level ran for 180 s with 30 s gaps between levels.
- `THINK_S=1`: each user sends one request, then waits 1 s.
- A level passes if p95 < 500 ms and errors < 1%.
- `drill` and `play` scaled the api HPA **from 1 to 4 replicas**. `health`
  only reached 2.

| Scenario (main request) | 10 VUs | 25 VUs | 50 VUs | 100 VUs |
|---|---|---|---|---|
| health (`GET /api/health`) p95 | 13 ms | 21 ms | 27 ms | 30 ms |
| drill (`POST /api/progress/attempts`) p95 | 30 ms | 35 ms | 36 ms | 37 ms |
| play (`POST …/decisions`) p95 | 24 ms | 27 ms | 29 ms | 31 ms |

## health: the floor (no auth, no database)

[Report](runs/20261225T064829Z-health/summary.md) ·
[latency plot](runs/20261225T064829Z-health/summary.latency.svg) ·
[replicas](runs/20261225T064829Z-health/replicas.svg)

| VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | Error rate | Replicas (min→max) |
|---|---|---|---|---|---|---|---|
| 10 | 1790 | 9.9 | 7.92 | 13 | 14 | 0.00% | 1 |
| 25 | 4458 | 24.8 | 11 | 21 | 26 | 0.00% | 1 |
| 50 | 8903 | 49.5 | 11 | 27 | 35 | 0.00% | 1 |
| 100 | 17816 | 99.0 | 9.50 | 30 | 41 | 0.00% | 2 |

## drill: answer submit (auth, profile row lock, 4 writes)

[Report](runs/20261225T064829Z-drill/summary.md) ·
[all requests](runs/20261225T064829Z-drill/summary.latency.svg) ·
[`attempt` only](runs/20261225T064829Z-drill/summary.attempt.latency.svg) ·
[replicas](runs/20261225T064829Z-drill/replicas.svg)

All requests:

| VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | Error rate | Replicas (min→max) |
|---|---|---|---|---|---|---|---|
| 10 | 1950 | 10.8 | 17 | 30 | 34 | 0.00% | 1 |
| 25 | 4878 | 27.1 | 13 | 35 | 58 | 0.00% | 1→2 |
| 50 | 9750 | 54.2 | 14 | 36 | 49 | 0.00% | 2→3 |
| 100 | 19500 | 108.3 | 14 | 38 | 51 | 0.01% | 3→4 |

The 0.01% is **1 failed request out of 19,500**. Prometheus recorded no 5xx
in the window, and there were no 401s or 409s (`loadtest_invalid_responses` = 0).
The k6 log doesn't say why it failed. It was most likely a dropped connection
on the client side, in Docker's port forwarding.

## play: `/play` decisions (the heaviest write)

[Report](runs/20261225T064829Z-play/summary.md) ·
[all requests](runs/20261225T064829Z-play/summary.latency.svg) ·
[`decision` only](runs/20261225T064829Z-play/summary.decision.latency.svg) ·
[replicas](runs/20261225T064829Z-play/replicas.svg)

All requests:

| VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | Error rate | Replicas (min→max) |
|---|---|---|---|---|---|---|---|
| 10 | 2746 | 15.3 | 13 | 23 | 29 | 0.00% | 1 |
| 25 | 6905 | 38.4 | 13 | 27 | 39 | 0.00% | 1→2 |
| 50 | 13776 | 76.5 | 12 | 28 | 46 | 0.00% | 2→4 |
| 100 | 27547 | 153.0 | 12 | 29 | 46 | 0.00% | 4 |

## HPA

The CPU column comes from `hpa.tsv`, the HPA's own reading as a percentage of
the 100m CPU request.

| Scenario | Peak replicas | First at 4 | Peak HPA CPU |
|---|---|---|---|
| health | 2 | never | 78% |
| drill | 4 | 07:15:16Z (100-VU level) | 102% |
| play | 4 | 07:30:05Z (50-VU level) | 150% |

The run was configured to start every scenario at 1 replica. The HPA scaled
out under load as designed. Latency stayed flat while it did, which suggests
the bottleneck the plan predicted (2 DB connections per pod) was **not** hit
at these levels with 1 s of think time.

## How to read these numbers: caveats

- **No knee was reached.** Every level up to 100 VUs passed with p95 under
  40 ms. Where the API actually breaks is still unknown; "100 users" is the
  highest level tested, not a limit that was found. A later run would need
  higher levels or `PROFILE=rate` to find it. Past ~200 VUs, k6 and the
  cluster share one laptop, so the numbers would start to measure the laptop.
- **A laptop is not the cloud.** k6, the k3d cluster, Prometheus and Grafana
  all shared one Apple M4 Pro, inside a 12-CPU / 7.75 GiB Docker VM. Requests
  went through Docker Desktop's port forwarding and Traefik.
- **Other projects' containers were running in the same Docker VM** (idle,
  but holding memory): `celerius_backend`, `celerius_frontend`,
  `celerius_postgres`, `celerius_redis`, `celerius_mailhog`, `lims-backend`,
  `lims-proxy`, `lims-mongo`.
- **The database was a throwaway in-cluster Postgres** (`postgres:16-alpine`,
  256Mi limit, emptyDir, direct connections), **not Supabase's Supavisor
  pooler**. Connection limits and latency differ from production in both
  directions, and the tables were almost empty: 100 synthetic accounts plus
  the seed content.
- **Auth used a stand-in JWKS issuer.** The API checked token signatures,
  audience and expiry exactly as in production; only the identity provider
  was a stand-in.
- **The HPA scales on CPU only** and was capped at 1–4 pods, with 2 DB
  connections each.
- **Single run, no repeats.** Quote the date and commit with any number.
- **RPS over-counts slightly.** It includes requests that finished in k6's
  10 s grace period after each level, so it can over-state by up to 10 s of
  traffic per 180 s level.
- **Server-side p95 is coarse.** Prometheus's histogram p95, maxed over 1-minute
  windows, peaked at 34 / 49 / 69 ms for health / drill / play. That is above
  some of k6's per-level p95s because `histogram_quantile` interpolates inside
  wide histogram buckets. Treat it as a rough cross-check, not a second
  measurement.
- The environment file says "1 uncommitted path". That path is
  `environment.md` itself: the shell creates the file before `git status`
  runs inside it. The code that ran is `e43f2ea` exactly.
- The laptop was on **AC power**, kept awake with `caffeinate`, during a quiet
  window.

## Reproduce

Build the cluster as in `loadtest/EXPLAINER.md` ("How to re-run", steps 0–3),
then run `loadtest/measure.sh`. It takes about 55 min.

To re-render any report byte for byte:
`node loadtest/results/report.mjs loadtest/results/runs/<dir>/summary.json --out /tmp/x`.
Each run directory also holds `hpa.tsv` (the HPA every 5 s), `prometheus.json`
(the raw series for the run window) and `k6.log`. In `k6.log`, the machine's
absolute checkout path has been replaced with `<repo>/`; nothing else was edited.
