# Load test results

## drill

**laptop k3d (M4 Pro, Docker VM 12 CPU/7.75 GiB), api HPA 1-4, 2 DB conns/pod, THINK_S=1, local data** · target `http://localhost:8088` · profile `vus` · 180s per level · 1s think time · p95 < 500 ms · errors < 1.00% · commit `e43f2ea`

```sh
BASE_URL=http://localhost:8088 LEVELS=10,25,50,100 STEP_S=180 GAP_S=30 THINK_S=1 loadtest/run.sh drill
```

### All requests

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) |
|---|---|---|---|---|---|---|---|---|---|
| 10 | 1950 | 10.8 | 17 | 30 | 34 | 65 | 0.00% | pass | 1 |
| 25 | 4878 | 27.1 | 13 | 35 | 58 | 179 | 0.00% | pass | 1→2 |
| 50 | 9750 | 54.2 | 14 | 36 | 49 | 74 | 0.00% | pass | 2→3 |
| 100 | 19500 | 108.3 | 14 | 38 | 51 | 93 | 0.01% | pass | 3→4 |

No level breached the thresholds: the knee is above the highest level tested.

![latency](summary.latency.svg)

### `attempt` requests only

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) |
|---|---|---|---|---|---|---|---|---|---|
| 10 | 1770 | 9.8 | 17 | 30 | 34 | 65 | 0.00% | pass | 1 |
| 25 | 4428 | 24.6 | 13 | 35 | 53 | 179 | 0.00% | pass | 1→2 |
| 50 | 8850 | 49.2 | 14 | 36 | 47 | 71 | 0.00% | pass | 2→3 |
| 100 | 17700 | 98.3 | 13 | 37 | 51 | 93 | 0.01% | pass | 3→4 |

No level breached the thresholds: the knee is above the highest level tested.

![attempt latency](summary.attempt.latency.svg)

RPS = requests ÷ step length. Requests finishing in k6's 10s `gracefulStop` tail are counted in their level, so RPS can over-state by up to 10s of traffic per step. Replicas from `hpa.tsv`: the api HPA's current replica count, lowest→highest sampled inside each level's window (— means no sample in that window).

Overall checks: 100.00% passed; overall error rate 0.00%.

Server-side view of the same window (#10's `/api/metrics`, read with Prometheus/Grafana — #20). k6 measures client-side, including network and the Ingress hop; the API histogram measures inside the middleware. A gap between them is time spent outside the app.

Run window: `2026-12-25T07:04:03Z` → `2026-12-25T07:17:33Z` (set Grafana's time range to it).

```promql
histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
histogram_quantile(0.95, sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket{route!="/api/metrics"}[1m])))
(sum(rate(potluck_http_requests_total{status_class="5xx"}[1m])) or vector(0)) / sum(rate(potluck_http_requests_total[1m]))
sum by (pod) (potluck_http_requests_in_progress)
sum by (pod) (rate(potluck_http_requests_total{route!="/api/metrics"}[1m]))
kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="api"}
kube_horizontalpodautoscaler_status_desired_replicas{horizontalpodautoscaler="api"}
```
