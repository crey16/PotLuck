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

This run used the 6-flop fixture, which fit the old 6-entry solve cache, so
every lookup was a hit. For all 25 flops, see
[play cache: before/after (#45)](#play-cache-beforeafter-45).

All requests:

| VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | Error rate | Replicas (min→max) |
|---|---|---|---|---|---|---|---|
| 10 | 2746 | 15.3 | 13 | 23 | 29 | 0.00% | 1 |
| 25 | 6905 | 38.4 | 13 | 27 | 39 | 0.00% | 1→2 |
| 50 | 13776 | 76.5 | 12 | 28 | 46 | 0.00% | 2→4 |
| 100 | 27547 | 153.0 | 12 | 29 | 46 | 0.00% | 4 |

## play cache: before/after (#45)

`load_solve` used to keep only 6 parsed solve files per pod, and the #21
`play` run used exactly those 6 flops, so it never missed. #45 sized the
cache to the whole pack (`maxsize=32`). These runs replay `play` over **all 25
flops** (`fixtures/play-hands-25.json`) against both images, back to back, in
one window on 2026-12-25, with the #21 settings (10/25/50/100 VUs, 180 s each,
1 s think time, HPA 1–4) and the api pods restarted before each run.

| Run | API image | Fixture | Directory |
|---|---|---|---|
| B (before) | `main` @ `7238648`, cache 6 (tag `potluck-api:k45-before-cache6`) | 25 flops | [`20261225T182022Z-play`](runs/20261225T182022Z-play/summary.md) |
| A (after) | #71 @ `5a98c73`, cache 32 (tag `potluck-api:k45-after-cache32`) | 25 flops | [`20261225T183606Z-play`](runs/20261225T183606Z-play/summary.md) |
| C (control) | same as A | 6 flops (`play-hands.json`) | [`20261225T185234Z-play`](runs/20261225T185234Z-play/summary.md) |

`decision` requests (`POST /api/play/hands/{id}/decisions`), client-side (k6),
in ms. Max RSS is the highest `process_resident_memory_bytes` of any api pod
inside the level's window.

| VUs | B p50 / p95 / p99 | A p50 / p95 / p99 | p95 A − B | C p50 / p95 / p99 | Max RSS/pod B → A (C) | Errors B / A / C |
|---|---|---|---|---|---|---|
| 10 | 17 / 43 / 61 | 13 / 27 / 33 | **−16** | 15 / 28 / 46 | 123 → 188 (108) MiB | 0.00% / 0.00% / 0.00% |
| 25 | 14 / 50 / 96 | 14 / 29 / 41 | **−21** | 15 / 28 / 39 | 129 → 192 (109) MiB | 0.00% / 0.00% / 0.00% |
| 50 | 13 / 72 / 156 | 12 / 33 / 67 | **−39** | 14 / 36 / 62 | 136 → 194 (111) MiB | 0.00% / 0.00% / 0.00% |
| 100 | 18 / 79 / 277 | 12 / 31 / 54 | **−48** | 14 / 33 / 50 | 160 → 196 (112) MiB | 0.00% / 0.00% / 0.00% |

All requests, p95: B 41 / 49 / 67 / 80 ms, A 26 / 28 / 32 / 30 ms, C 26 / 27
/ 34 / 32 ms at 10 / 25 / 50 / 100 VUs.

| Also recorded | B | A | C |
|---|---|---|---|
| Server-side decision p95, median of 15 s samples at 10/25/50/100 VUs (ms) | 42 / 47 / 49 / 46 | 25 / 32 / 37 / 35 | 24 / 25 / 36 / 39 |
| Server-side decision p95, worst sample at 100 VUs (ms) | 239 | 64 | 70 |
| Peak HPA CPU (% of the 100m request) | 315% | 141% | 144% |
| Replicas | 1 → 4 (4 from the 25-VU level) | 1 → 4 | 1 → 4 |
| Restarts / OOMKilled | 0 / 0 | 0 / 0 | 0 / 0 |
| Load average (1/5/15 min) at start → end | 2.83 4.09 11.64 → 20.03 10.56 10.13 | 6.63 8.54 9.38 → 4.86 6.08 6.76 | 4.98 5.98 6.69 → 4.94 5.22 5.78 |

**Verdict: the full cache wins at every level, by more than the Plan
expected.** All three runs are valid per `verdict.mjs` (0 × 401/409, 0.00%
errors). At 100 VUs the decision p95 drops from 79 to 31 ms (−48 ms), which
is the #21 figure (31 ms) exactly, and the tail improves more (p99 277 → 54
ms). With 25 flops and cache 32 the latency matches the 6-flop warm control
(C) within 2–3 ms, so the remaining cost of a cold first miss per flop per pod
is invisible at this resolution. The misses also cost CPU: the HPA read
peaked at 315% with cache 6 against 141% with cache 32, and B reached 4
replicas a level earlier. Research predicted "a few ms" of p95; the measured
gap is larger because each miss holds the GIL for ~3.5 ms and requests queue
behind it on a pod that already runs above its CPU request.

**Memory:** the cache-32 pods peaked at **196 MiB** (Plan ceiling 256 MiB,
limit 384Mi). B's pods sat at up to 160 MiB even though they hold only 6
flops: about 4 MiB is allocated per miss, and the churn fragments the heap.
C (6 flops cached) shows the live baseline at ~110 MiB. A's 196 MiB is above
the pod's 128Mi memory **request**, so the follow-up from #45's Plan applies:
raise `requests.memory` to 192Mi so the scheduler reserves what the pod uses.
Not done in #45 (no manifest changes there); done in #74.

Caveats specific to these runs, on top of the general ones below:

- **B ended with a load-average spike** (1-min 20.0 at the end, after 2.8 at
  the start). Something else on the laptop was busy during the 100-VU level
  of B (`XProtectRemediatorAdload` was at ~80% CPU right after the run, and
  other agents were running light jobs). It can only have hurt B's 100-VU
  numbers; B is already ~20 ms worse than A at 10–25 VUs, when the load was
  low, so the conclusion does not depend on that level.
- **Same tooling for all three:** the loadtest harness ran from #71's head
  `5a98c73` each time; only the api image changed. The environment files'
  "uncommitted paths" are the new run files themselves plus in-progress
  edits to `ci.yml` and to a comment and guard test in `api/`, none of which
  are in the harness or in either image (both images were built from clean
  trees before the window).
- **Image check:** each run's `environment.md` records the api pods' image
  ID (`c2941fa5…` for B, `a4002cb3…` for A and C), and the pods ran tags
  `k45-before-cache6` and `k45-after-cache32` respectively. The 1-VU 20 s
  warm-up that `measure.sh` runs before each scenario deals a handful of
  hands, so the first level starts with a slightly warm pod in all runs.
- **The in-cluster Postgres was reused** from the #21 window (emptyDir, same
  pod), so `play_hands` already held ~8k synthetic rows before B. All three
  runs saw the same database, growing in the same way.
- **Single runs, one window, no repeats.** The difference is large compared
  with the run-to-run noise #21 suggests, but it is one sample each.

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
