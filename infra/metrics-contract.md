# Metrics contract — `GET /api/metrics`

This file freezes the Prometheus metric names, types and labels the FastAPI
half of PotLuck exposes. Dashboards (#20) and the load test (#21) query these
names; the HPA design in `deploy/k8s/DESIGN.md` (#7, §6) may scale on them.
**Renaming a metric, adding or removing a label, or changing a bucket edge is
a contract change**: update this file in the same commit, and check the
dashboards and alerts that query it. `api/test_metrics.py` fails if a metric
or bucket here drifts from `api/observability.py`.

Source of truth for recording: `api/observability.py` (the M8.8A request
middleware — the same one that writes the `api.request` JSON log line, so the
log and the metrics can never disagree about route or duration). Source of
truth for exposure: `api/metrics.py`.

## Access

| `METRICS_TOKEN` | Request | Response |
|---|---|---|
| unset or empty | anything | **404** `{"detail":"Not Found"}` — indistinguishable from no route |
| set | no `Authorization` header | **401**, `WWW-Authenticate: Bearer realm="metrics"` |
| set | `Authorization` not `Bearer <METRICS_TOKEN>` | **403** |
| set | `Authorization: Bearer <METRICS_TOKEN>` | **200**, Prometheus text format (`text/plain; version=0.0.4`), `Cache-Control: no-store` |

The token is compared with `hmac.compare_digest` and read per request. The
route is excluded from the OpenAPI schema.

- **Vercel**: do not set `METRICS_TOKEN`. Production then exposes nothing.
- **Kubernetes (#7)**: the Ingress routes `/api` → the `api` Service, so
  `/api/metrics` is reachable from the internet and **the token is the
  guard**. Store it in a Secret, mount it into the api pod as
  `METRICS_TOKEN`, and give Prometheus the same value:

  ```yaml
  scrape_configs:
    - job_name: potluck-api
      metrics_path: /api/metrics
      authorization:
        type: Bearer
        credentials_file: /etc/prometheus/secrets/potluck-metrics/token
      kubernetes_sd_configs: [{ role: pod }]
      # relabel to keep only the api pods' port 8000
  ```

  (A `ServiceMonitor` takes the same Secret via `spec.endpoints[].authorization`.)
  Optionally add an Ingress rule that denies `/api/metrics`, which makes the
  endpoint in-cluster only and the token defence in depth. This answers
  DESIGN.md open question 8: **token, with an optional Ingress deny**.

## The serverless caveat

On Vercel each function instance holds its own in-process registry, starts
on demand and is discarded within minutes. A scrape there would hit one
arbitrary instance and see counters that reset whenever it is recycled —
not a fleet-wide number, and not a stable series. That is why the endpoint
is off there by default. **The meaningful target is the long-lived k8s api
pods**, where one scrape per pod every 15–30s gives continuous counters that
`rate()` can work with. For Vercel performance, keep using the M8.8A JSON
log line (`PERF_LOG=1`, `scripts/perf-baseline.ts --ingest`).

## Process model

The api runs as a single uvicorn process per pod, so the default in-process
registry is correct and no multiprocess setup is needed.

If the pod is ever run with `--workers N > 1` (or under gunicorn), each worker
has its own registry and a scrape would see only the worker that answered. In
that case:

1. Set `PROMETHEUS_MULTIPROC_DIR` to an empty, writable directory (an
   `emptyDir` volume) **before** the process starts, and wipe it on start.
2. `api/observability.py` then skips the process/platform/GC collectors and
   `api/metrics.py` serves `MultiProcessCollector` over the shared files.
   The in-flight gauge is declared `multiprocess_mode="livesum"`, so it sums
   live workers only.
3. Under gunicorn, call `prometheus_client.multiprocess.mark_process_dead(pid)`
   from the `child_exit` hook.

Prefer scaling pods over workers: the HPA already does that, and it keeps
this whole section unnecessary.

## Metrics

All application metrics carry the `potluck_` prefix. Labels are bounded by
construction — there is no label whose values come from user input.

### `potluck_http_requests_total`

| | |
|---|---|
| Type | counter |
| Labels | `method`, `route`, `status_class` |
| Meaning | One increment per request that finished in the API middleware, including errors. |

### `potluck_http_request_duration_seconds`

| | |
|---|---|
| Type | histogram (`_bucket`, `_sum`, `_count`) |
| Labels | `method`, `route` (+ `le` on `_bucket`) |
| Meaning | Wall time inside the middleware, from request start to response object (FastAPI routing, validation, the handler, DB time). Excludes the platform's container start, TLS and the Ingress hop. |
| Buckets (s) | `0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.5, 5.0, 10.0, 30.0`, `+Inf` |

Why these edges: `histogram_quantile` interpolates linearly within a bucket,
so resolution is only as good as the edges around the quantile you ask for.

- `0.005`–`0.1`: warm requests — health checks, solve-pack lookups, single
  indexed queries.
- `0.2, 0.3, 0.5, 0.75, 1.0`: dense through the **300–800ms cold-start band**
  (runtime boot + first JWKS fetch + first pool connection), so a cold-skewed
  p95 lands between close edges instead of being smeared across 0.25–1.0.
- `1.5, 2.5, 5.0`: slow DB / pool contention (the pool is small — DESIGN.md §5).
- `10.0`: Vercel's free-plan function timeout; anything above it would have
  been killed there.
- `30.0`: the psycopg pool acquisition / Next proxy timeout (~30s, PR #27).
  Requests past it are hung, and only `+Inf` remains.

15 edges × routes (~40) × methods in use keeps the histogram to a few hundred
series per pod.

### `potluck_http_requests_in_progress`

| | |
|---|---|
| Type | gauge |
| Labels | `method` |
| Meaning | Requests currently inside the middleware on this process. The direct "work waiting on this pod" signal DESIGN.md §6 lists for autoscaling: it rises when requests queue on the DB pool even while CPU stays flat. |

### `potluck_http_request_exceptions_total`

| | |
|---|---|
| Type | counter |
| Labels | `method`, `route`, `exception` |
| Meaning | Unhandled exceptions escaping a route (each also counts as a `5xx` in `potluck_http_requests_total`). `exception` is the class name only (e.g. `RuntimeError`, `OperationalError`), truncated to 64 characters — never the message, which can contain row data. A deliberate `HTTPException` is a response, not an exception, and does not count here. |

`_created` series are disabled (`disable_created_metrics()`), so counters
and histograms export only the samples listed above.

### Default collectors

Registered on the same registry when not in multiprocess mode:

| Prefix | Source | Notes |
|---|---|---|
| `process_*` | `ProcessCollector` | CPU seconds, resident/virtual memory, open fds, start time. Reads `/proc`, so **Linux only** — empty on a macOS dev machine, populated in a pod. |
| `python_info` | `PlatformCollector` | Interpreter version/implementation, as labels on a constant 1. |
| `python_gc_*` | `GCCollector` | Collections, collected and uncollectable objects per generation. |

## Label values

| Label | Values | Rule |
|---|---|---|
| `method` | `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `OTHER` | Anything outside the set folds to `OTHER` — Starlette accepts any token as a method, and each would otherwise be a new series. |
| `route` | Starlette's matched route **template**, e.g. `/api/play/hands/{hand_id}`; `unmatched` for a request no route matched | Never the raw path (one series per UUID) and never the query string (user input). A 404 flood adds one series. |
| `status_class` | `1xx`, `2xx`, `3xx`, `4xx`, `5xx` (`unknown` outside 100–599) | The class, not the code, to keep the series count fixed. Use the M8.8A log line when you need the exact code. |
| `exception` | Python exception class name | Bounded by the code base, not by input. |

`/api/metrics` itself is instrumented like any other route
(`route="/api/metrics"`); filter it out with `route!="/api/metrics"` when it
matters.

## Example PromQL

These are the queries #20's dashboards and #21's load-test report start from.
Use a window of at least 4× the scrape interval.

```promql
# Throughput — requests per second, whole api tier
sum(rate(potluck_http_requests_total{route!="/api/metrics"}[5m]))

# Throughput per route
sum by (route) (rate(potluck_http_requests_total{route!="/api/metrics"}[5m]))

# RPS per pod (the HPA's custom-metric candidate)
sum by (pod) (rate(potluck_http_requests_total{route!="/api/metrics"}[2m]))

# Latency quantiles, whole tier (swap 0.5 / 0.95 / 0.99)
histogram_quantile(0.50, sum by (le) (rate(potluck_http_request_duration_seconds_bucket[5m])))
histogram_quantile(0.95, sum by (le) (rate(potluck_http_request_duration_seconds_bucket[5m])))
histogram_quantile(0.99, sum by (le) (rate(potluck_http_request_duration_seconds_bucket[5m])))

# p95 per route
histogram_quantile(0.95,
  sum by (le, route) (rate(potluck_http_request_duration_seconds_bucket[5m])))

# Mean latency
sum(rate(potluck_http_request_duration_seconds_sum[5m]))
  / sum(rate(potluck_http_request_duration_seconds_count[5m]))

# Error rate — share of requests answered 5xx
sum(rate(potluck_http_requests_total{status_class="5xx"}[5m]))
  / sum(rate(potluck_http_requests_total[5m]))

# Client-error rate (auth failures, validation) — watch separately; a 4xx
# spike in a load test usually means the test, not the service, is wrong
sum(rate(potluck_http_requests_total{status_class="4xx"}[5m]))
  / sum(rate(potluck_http_requests_total[5m]))

# Unhandled exceptions per second, by type
sum by (exception) (rate(potluck_http_request_exceptions_total[5m]))

# Requests in flight, per pod
sum by (pod) (potluck_http_requests_in_progress)

# SLO-style: share of requests faster than 500ms (an exact bucket edge)
sum(rate(potluck_http_request_duration_seconds_bucket{le="0.5"}[5m]))
  / sum(rate(potluck_http_request_duration_seconds_count[5m]))
```

The `pod` label in the per-pod queries comes from Kubernetes service
discovery relabelling, not from the application.
