# Load test results

## play

**laptop k3d (M4 Pro, Docker VM 12 CPU/7.75 GiB), api HPA 1-4, 2 DB conns/pod, THINK_S=1, local data, 25 flops, cache 32 (image from PR head 5a98c73)** · target `http://localhost:8088` · profile `vus` · 180s per level · 1s think time · p95 < 500 ms · errors < 1.00% · fixture `../fixtures/play-hands-25.json` · commit `5a98c73`

```sh
BASE_URL=http://localhost:8088 LEVELS=10,25,50,100 STEP_S=180 GAP_S=30 THINK_S=1 PLAY_FIXTURE=../fixtures/play-hands-25.json loadtest/run.sh play
```

### All requests

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) | Max RSS/pod (MiB) |
|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 2757 | 15.3 | 11 | 26 | 38 | 87 | 0.00% | pass | 1 | 188 |
| 25 | 6966 | 38.7 | 12 | 28 | 44 | 100 | 0.00% | pass | 1→2 | 192 |
| 50 | 13883 | 77.1 | 9.63 | 32 | 65 | 167 | 0.00% | pass | 2→4 | 194 |
| 100 | 27785 | 154.4 | 10 | 30 | 52 | 166 | 0.00% | pass | 4 | 196 |

No level breached the thresholds: the knee is above the highest level tested.

![latency](summary.latency.svg)

### `decision` requests only

| Concurrent VUs | Requests | RPS | p50 ms | p95 ms | p99 ms | max ms | Error rate | Thresholds | Replicas (min→max) | Max RSS/pod (MiB) |
|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 1791 | 9.9 | 13 | 27 | 33 | 85 | 0.00% | pass | 1 | 188 |
| 25 | 4471 | 24.8 | 14 | 29 | 41 | 100 | 0.00% | pass | 1→2 | 192 |
| 50 | 8941 | 49.7 | 12 | 33 | 67 | 167 | 0.00% | pass | 2→4 | 194 |
| 100 | 17858 | 99.2 | 12 | 31 | 54 | 166 | 0.00% | pass | 4 | 196 |

No level breached the thresholds: the knee is above the highest level tested.

![decision latency](summary.decision.latency.svg)

RPS = requests ÷ step length. Requests finishing in k6's 10s `gracefulStop` tail are counted in their level, so RPS can over-state by up to 10s of traffic per step. Replicas from `hpa.tsv`: the api HPA's current replica count, lowest→highest sampled inside each level's window (— means no sample in that window). Max RSS/pod from `prometheus.json`: the largest `process_resident_memory_bytes` of any api pod sampled inside each level's window, in MiB (— means no sample in that window).

Overall checks: 100.00% passed; overall error rate 0.00%.

Server-side view of the same window (#10's `/api/metrics`, read with Prometheus/Grafana — #20). k6 measures client-side, including network and the Ingress hop; the API histogram measures inside the middleware. A gap between them is time spent outside the app.

Run window: `2026-12-25T18:38:12Z` → `2026-12-25T18:51:48Z` (set Grafana's time range to it).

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
