# Load test results

## play

**laptop k3d (M4 Pro, Docker VM 12 CPU/7.75 GiB), api HPA 1-4, 2 DB conns/pod, THINK_S=1, local data, 6 flops, cache 32 (image from PR head 5a98c73), warm-cache control** · target `http://localhost:8088` · profile `vus` · 180s per level · 1s think time · p95 < 500 ms · errors < 1.00% · fixture `../fixtures/play-hands.json` · commit `5a98c73`

```sh
BASE_URL=http://localhost:8088 LEVELS=10,25,50,100 STEP_S=180 GAP_S=30 THINK_S=1 PLAY_FIXTURE=../fixtures/play-hands.json loadtest/run.sh play
```

### All requests

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) | Max RSS/pod (MiB) |
|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 2749 | 15.3 | 12 | 26 | 60 | 122 | 0.00% | pass | 1→2 | 108 |
| 25 | 6936 | 38.5 | 13 | 27 | 38 | 67 | 0.00% | pass | 2 | 109 |
| 50 | 13751 | 76.4 | 12 | 34 | 60 | 193 | 0.00% | pass | 2→4 | 111 |
| 100 | 27466 | 152.6 | 12 | 32 | 51 | 85 | 0.00% | pass | 4 | 112 |

No level breached the thresholds: the knee is above the highest level tested.

![latency](summary.latency.svg)

### `decision` requests only

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) | Max RSS/pod (MiB) |
|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 1781 | 9.9 | 15 | 28 | 46 | 122 | 0.00% | pass | 1→2 | 108 |
| 25 | 4470 | 24.8 | 15 | 28 | 39 | 67 | 0.00% | pass | 2 | 109 |
| 50 | 8895 | 49.4 | 14 | 36 | 62 | 187 | 0.00% | pass | 2→4 | 111 |
| 100 | 17857 | 99.2 | 14 | 33 | 50 | 80 | 0.00% | pass | 4 | 112 |

No level breached the thresholds: the knee is above the highest level tested.

![decision latency](summary.decision.latency.svg)

RPS = requests ÷ step length. Requests finishing in k6's 10s `gracefulStop` tail are counted in their level, so RPS can over-state by up to 10s of traffic per step. Replicas from `hpa.tsv`: the api HPA's current replica count, lowest→highest sampled inside each level's window (— means no sample in that window). Max RSS/pod from `prometheus.json`: the largest `process_resident_memory_bytes` of any api pod sampled inside each level's window, in MiB (— means no sample in that window).

Overall checks: 100.00% passed; overall error rate 0.00%.

Server-side view of the same window (#10's `/api/metrics`, read with Prometheus/Grafana — #20). k6 measures client-side, including network and the Ingress hop; the API histogram measures inside the middleware. A gap between them is time spent outside the app.

Run window: `2026-12-25T18:55:27Z` → `2026-12-25T19:09:03Z` (set Grafana's time range to it).

```promql
histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
histogram_quantile(0.95, sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
(sum(rate(potluck_http_requests_total{status_class="5xx"}[1m])) or vector(0)) / sum(rate(potluck_http_requests_total[1m]))
sum by (pod) (potluck_http_requests_in_progress)
sum by (pod) (rate(potluck_http_requests_total{route!="/api/metrics"}[1m]))
kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="api"}
kube_horizontalpodautoscaler_status_desired_replicas{horizontalpodautoscaler="api"}
max by (pod) (process_resident_memory_bytes{job="potluck-api"})
```
