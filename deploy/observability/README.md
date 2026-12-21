# Observability — Prometheus + Grafana as code (issue #20)

Scrape config, recording rules, alerts and the Grafana dashboard for the
FastAPI tier, all provisioned from this folder — nothing is hand-built in a UI.

**Every application metric name comes from `infra/metrics-contract.md` (#10).**
The only other names used are kube-state-metrics' (pod count, HPA replicas),
and every panel that uses them says so. If the contract changes a name, label
or bucket edge, this folder changes in the same PR.

| Path | What |
|---|---|
| `prometheus/prometheus.yml` | **In-cluster** config: `potluck-api` job via `kubernetes_sd_configs` (role `pod`, namespace `potluck`, label `app.kubernetes.io/name=api`, port `http`), bearer token from a file, plus a `kube-state-metrics` job. |
| `prometheus/prometheus.local.yml` | **Local** config: the same `potluck-api` job against a static `host.docker.internal:8812`. |
| `prometheus/rules.yml` | Recording rules (RPS, RPS by route/pod, p50/p95/p99, p95 by route, mean, <500ms share, 4xx/5xx ratios, exceptions by class) and three alerts. |
| `prometheus/rules.test.yml` | `promtool test rules` unit tests for the rules and alerts. |
| `grafana/provisioning/datasources/prometheus.yaml` | Prometheus datasource with fixed uid `potluck-prometheus`. |
| `grafana/provisioning/dashboards/potluck.yaml` | File provider loading `grafana/dashboards/` into a "PotLuck" folder. |
| `grafana/dashboards/potluck-api.json` | The **PotLuck API** dashboard (uid `potluck-api`). |
| `compose.yaml` | Local Prometheus (`:19090`) + Grafana (`:13001`). |

Two Prometheus files rather than one with both jobs: a static
`host.docker.internal` target inside the cluster would be a permanently DOWN
target that trips `PotLuckApiScrapeDown`, and a `kubernetes_sd` job outside a
cluster has no API server. Both files use the same job name and the same
`rules.yml`, so the dashboard and alerts are identical in both places.

## Conventions worth knowing

- **`/api/metrics` is excluded everywhere** — `route!="/api/metrics"` on every
  recording rule and every dashboard query, not only the throughput ones as in
  the contract's examples. Prometheus hits that route every 15s per pod; left
  in, those sub-5ms 2xx responses drag p50 down and dilute the 5xx ratio, most
  of all on an idle tier where they are the only traffic.
  `rules.test.yml` fails if the filter is dropped from the 5xx ratio.
- **Windows are 5m** (2m for per-pod RPS), as in the contract; scrape and
  evaluation interval are 15s, so every window is ≥ 4× the scrape interval.
- **The dashboard queries raw series**, not the recording rules, so it also
  works against a Prometheus that has not loaded `rules.yml` (e.g. a managed
  one). The recording rules feed the alerts, #21's load-test report, and a
  future HPA adapter (`potluck:http_requests:rate2m_by_pod`).
- **Alert thresholds are starting points**, commented as such in `rules.yml`:
  p95 > 1s for 10m, 5xx > 5% for 5m, both gated on > 0.2 rps so a quiet tier
  does not page; scrape down for 5m. Replace with numbers from #21.
- `process_*` panels (CPU, RSS) are empty on macOS — `ProcessCollector` reads
  `/proc` — and populated in a Linux pod.

## Dashboard

Rows: **Overview** (RPS, p95, 5xx ratio, 4xx ratio, in flight, api pods) ·
**Throughput** (total, by route) · **Latency** (p50/p95/p99, p95 by route,
top-10 slow routes table with p99 and RPS) · **Errors** (4xx/5xx ratio, rate
by status class, unhandled exceptions by class) · **Saturation** (in-flight by
pod, CPU, RSS) · **Kubernetes — requires kube-state-metrics** (api Deployment
replicas vs available; HPA current vs desired vs min/max).

The Kubernetes row reads "No data" locally and until kube-state-metrics is in
the cluster. `$namespace` (default `potluck`) only affects that row.

## Run it locally

Needs Docker and a checkout whose api has `/api/metrics` (#10). Until #10 is
merged, run that branch without checking it out:

```sh
# 1. The api, from the #10 branch, on :8812 (no DB needed for /api/health)
mkdir -p /tmp/api10 && git archive origin/feat/10-metrics | tar -x -C /tmp/api10
cd /tmp/api10
METRICS_TOKEN=devtoken PERF_LOG=0 \
  ~/PycharmProjects/PotLuck/.venv/bin/python -m uvicorn api.index:app --host 0.0.0.0 --port 8812

# 2. Prometheus + Grafana, sharing the token
cd ~/PycharmProjects/PotLuck
printf %s devtoken > deploy/observability/secrets/metrics-token   # git-ignored
docker compose -f deploy/observability/compose.yaml up -d

# 3. Traffic (a mix of 2xx / 4xx; /api/content/modules is a 5xx + RuntimeError
#    with no DATABASE_URL, which exercises the error and exception panels)
for i in $(seq 200); do
  curl -s -o /dev/null localhost:8812/api/health
  curl -s -o /dev/null localhost:8812/api/friends
  curl -s -o /dev/null localhost:8812/api/content/modules
done
```

- Prometheus: <http://localhost:19090/targets> — `potluck-api` should be UP.
  A 401/403 there means the token file and `METRICS_TOKEN` differ.
- Grafana: <http://localhost:13001> (admin / `$GRAFANA_ADMIN_PASSWORD`,
  default `admin`) opens on **PotLuck API**. Wait ~5 minutes for the 5m
  windows to fill.

Headless checks (no browser):

```sh
curl -s localhost:19090/api/v1/targets | jq '.data.activeTargets[] | {job: .labels.job, health}'
curl -s 'localhost:19090/api/v1/query?query=potluck:http_request_duration_seconds:p95_5m'
curl -s -u admin:admin 'localhost:13001/api/search?query=PotLuck'
```

Tear down: `docker compose -f deploy/observability/compose.yaml down -v`.

## Validate

promtool ships in the Prometheus image, so no local install is needed. From
`deploy/observability/`:

```sh
[ -s secrets/metrics-token ] || printf %s placeholder > secrets/metrics-token
pt() { docker run --rm -v "$PWD/prometheus:/cfg:ro" -w /cfg \
         -v "$PWD/prometheus/rules.yml:/etc/prometheus/rules.yml:ro" \
         -v "$PWD/secrets/metrics-token:/etc/prometheus/secrets/potluck-metrics/token:ro" \
         --entrypoint promtool prom/prometheus:v3.5.0 "$@"; }
pt check config prometheus.yml
pt check config prometheus.local.yml
pt check rules rules.yml
pt test rules rules.test.yml
python3 -m json.tool grafana/dashboards/potluck-api.json > /dev/null
```

`check config` **fails** if the bearer `credentials_file` does not exist, which
is why the function mounts `secrets/metrics-token` at the path the configs
name; any non-empty value passes the check.

## Mapping into Kubernetes (#7)

`prometheus.yml` is written for the cluster, but the cluster does not exist
yet — #7 has a skeleton (PR #30) and the real manifests are human-written.
Every cluster-specific value is marked `PLACEHOLDER(#7)` in the files.

| Piece here | In the cluster |
|---|---|
| `prometheus/prometheus.yml` + `rules.yml` | A ConfigMap (e.g. `configMapGenerator` from these two files) mounted at `/etc/prometheus/`. With kube-prometheus-stack instead, translate the job to a `PodMonitor`/`ServiceMonitor` (selector `app.kubernetes.io/name: api`, port `http`, path `/api/metrics`, `authorization` from the Secret) and `rules.yml` to a `PrometheusRule`. |
| `secrets/metrics-token` | A Secret created **out of git** (DESIGN.md §4), mounted into the Prometheus pod at `/etc/prometheus/secrets/potluck-metrics/token` and into the api pod as env `METRICS_TOKEN` — the same value. |
| Prometheus RBAC | `kubernetes_sd_configs` needs a ServiceAccount allowed to `get/list/watch` pods (and endpoints/services for the kube-state-metrics job) in `potluck`. Not in this folder. |
| `grafana/provisioning/**` | Two ConfigMaps mounted at `/etc/grafana/provisioning/{datasources,dashboards}`; set the datasource `url` to the in-cluster Prometheus Service. |
| `grafana/dashboards/*.json` | A ConfigMap mounted at `/var/lib/grafana/dashboards/potluck` (or a kube-prometheus-stack sidecar ConfigMap labelled `grafana_dashboard: "1"`). |

### What waits on #7

1. **The cluster itself**, and the choice of monitoring stack (self-hosted
   kube-prometheus-stack vs GKE Managed Prometheus vs Grafana Cloud —
   DESIGN.md §11). That decides whether the scrape job stays as raw
   `kubernetes_sd_configs` or becomes a `PodMonitor`.
2. **The METRICS_TOKEN Secret** and its mounts into both pods.
3. **kube-state-metrics** — the pod-count and HPA panels have no data without
   it; its Service label is assumed to be `app.kubernetes.io/name=kube-state-metrics`.
4. **The HPA policy** (DESIGN.md §6, open question 4). The HPA panel works for
   any policy; if the policy scales on RPS, `potluck:http_requests:rate2m_by_pod`
   is the series a prometheus-adapter rule would expose.
5. **Optional Ingress deny for `/api/metrics`** (contract §Access) — the token
   is the guard either way.
6. **Live-data screenshots** for #20's acceptance criteria, from the cluster.

The labels the SD job matches (`namespace: potluck`,
`app.kubernetes.io/name: api`, container port `http`/8000, HPA and Deployment
named `api`) are taken from the #7 skeleton on `origin/feat/7-k8s`; recheck
them against the finished manifests.
