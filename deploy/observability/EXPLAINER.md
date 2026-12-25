# Prometheus and Grafana for PotLuck — a plain-English explainer

Issue #20. This folder watches the PotLuck API while it runs on the local
Kubernetes cluster from #7. It was **built with AI coding agents**, like the
rest of this repo; nobody hand-wrote it. `README.md` is the reference (file
list, commands); this file explains what it does and what the proof showed.

## What the two programs do here

- **Prometheus** is a time-series database that *pulls*. Every 15 seconds it
  asks each api pod for `/api/metrics` — a page of counters the API keeps
  (requests by route and status, a latency histogram, requests in flight,
  memory, CPU) — and stores the numbers with a timestamp. It also runs
  *recording rules* (pre-computed answers such as "p95 latency over 5
  minutes") and *alert rules* (conditions that should wake someone up).
- **Grafana** draws those numbers. It asks Prometheus questions in PromQL and
  turns the answers into the **PotLuck API** dashboard. It stores nothing of
  its own that matters: the datasource and the dashboard are provisioned from
  files in this folder at startup, and edits in the UI are refused.
- **kube-state-metrics** is a small helper that turns what Kubernetes knows
  (how many api pods exist, what the autoscaler wants, what CPU it sees) into
  numbers Prometheus can scrape. The API cannot report its own pod count.

## How it is wired into the cluster

```
kubectl apply -k deploy/k8s/overlays/local     # the app (#7)
deploy/k8s/overlays/local/create-secrets.sh
deploy/observability/k8s/create-secrets.sh     # random Grafana admin password
kubectl apply -k deploy/observability          # this folder
kubectl -n potluck port-forward svc/grafana 13001:3000
```

- `kustomization.yaml` wraps the **same** `prometheus/*.yml` and
  `grafana/**` files that `compose.yaml` mounts into ConfigMaps. There is one
  copy of each config, used by both the laptop compose stack and the cluster.
- `k8s/prometheus.yaml`, `k8s/grafana.yaml`, `k8s/kube-state-metrics.yaml`,
  `k8s/rbac.yaml` are plain manifests. All three run in the app's `potluck`
  namespace and pass its Pod Security `restricted` rules (non-root,
  read-only filesystem, no capabilities).
- **The token.** `/api/metrics` answers 401/403 without the right bearer
  token (infra/metrics-contract.md). Prometheus mounts **only** the
  `METRICS_TOKEN` key of the app's own `potluck-api` Secret as a file. There
  is one copy of the token, so Prometheus and the API can never disagree, and
  Prometheus never sees the `DATABASE_URL` in that same Secret.
- **Permissions** are a namespaced Role (list/watch pods, services,
  endpoints; and deployments/HPAs for kube-state-metrics). No ClusterRole,
  and nothing can read a Secret through the API.
- **No Ingress.** Grafana and Prometheus are reached with `port-forward`
  only. Nothing new is exposed on port 8088.
- **Storage is an emptyDir** with 2 days' retention. A Prometheus restart
  loses history. That is fine for a laptop cluster and a load-test session;
  it is not a long-term metrics store.
- Nothing outside `deploy/observability/` changed: `deploy/k8s` is untouched.

## What each dashboard row answers

| Row | Question it answers |
|---|---|
| **Overview** | Right now: how busy (req/s), how slow (p95), how broken (5xx share), how often callers get it wrong (4xx share), how much is queued (in flight), how many api pods. |
| **Throughput** | Requests per second in total and per route — which endpoints the traffic actually hits. |
| **Latency** | p50/p95/p99 for the whole tier, p95 per route, and a "top slow routes" table (p95, p99 and req/s side by side), so a slow but rare route is not mistaken for the problem. |
| **Errors** | 4xx vs 5xx share over time, requests by status class, and unhandled exceptions by Python class (`UndefinedTable`, `PoolTimeout`, …) — the "why" behind a 5xx. |
| **Saturation** | Requests in flight per pod (queueing shows here before CPU moves, because the API mostly waits on the database), CPU per pod, memory per pod. |
| **Kubernetes** | api pods (replicas vs available), the autoscaler's current/desired/min/max replicas, and the CPU percentage the autoscaler acts on against its 70% target. |

Every query excludes `/api/metrics` itself: Prometheus calls it every 15s per
pod, and those sub-5ms answers would otherwise flatter p50 and dilute the
error share on a quiet tier.

A **rate window** drop-down (1m / 2m / 5m, default 5m) sets the window of
every rate and percentile. 5m matches the recording rules and alerts; use 1m
while #21's load test steps through concurrency levels, so one step does not
blur into the next (1m is still four times the 15s scrape interval).

## Recording rules and alerts, and why those thresholds

`prometheus/rules.yml` holds 12 recording rules (req/s total, by route and by
pod; p50/p95/p99; p95 by route; mean; share under 500ms; 4xx and 5xx shares;
exceptions by class) and 3 alerts:

| Alert | Fires when | Why that number |
|---|---|---|
| `PotLuckApiHighP95Latency` | p95 > 1s for 10 min, and traffic > 0.2 req/s | 1s sits above the 300–800ms band where a freshly started pod's first requests land (JWKS fetch, first DB connection), so a scale-up does not page. The traffic floor stops two slow requests on an idle tier from firing it. |
| `PotLuckApiHigh5xxRate` | 5xx share > 5% for 5 min, same floor | Low enough to catch a broken route that gets real traffic, high enough that one failure among a handful of requests does not fire. |
| `PotLuckApiScrapeDown` | a target unscrapable for 5 min | Either the pods are gone or the token is wrong (Prometheus' target page then shows 401/403). |

**These are starting points, not measured SLOs.** #21's load test is meant
to replace the latency number with one measured on this cluster; no such
measurement exists yet (see "What is not done").

## Alternatives considered

- **kube-prometheus-stack (Helm, Prometheus Operator).** The standard choice
  for a real cluster: ServiceMonitors, PrometheusRules, Alertmanager, node
  exporters and dozens of dashboards. Rejected *for now* because it installs
  CRDs and an operator cluster-wide — several hundred MB and many pods on a
  laptop — to run one scrape job, and the job and rules here translate
  directly to a `PodMonitor` and a `PrometheusRule` when a cloud cluster
  exists (README.md, "Mapping into Kubernetes").
- **A separate `monitoring` namespace.** Conventional, but a pod cannot mount
  a Secret from another namespace, so the metrics token would need a second
  copy kept in sync by hand or by another operator. Staying in `potluck`
  keeps one token and namespaced permissions.
- **Managed Prometheus / Grafana Cloud.** Right for a cloud cluster; wrong
  for a laptop proof that must not send data anywhere.
- **A ClusterRole and cluster-wide discovery.** Not needed: everything to
  watch lives in one namespace.
- **cAdvisor for CPU.** The api already exports `process_cpu_seconds_total`
  from inside its Linux container, and the HPA's own CPU view comes from
  kube-state-metrics, so the kubelet's cAdvisor endpoint (which needs node
  permissions) is not required.

## The local proof (2026-12-23/24, laptop only)

Run against a throwaway k3d cluster (k3s v1.35.5) on an Apple M4 Pro laptop
(12 cores, 48 GB; Docker Desktop VM 12 CPUs, 7.75 GiB), with no production
database, no Supabase and no traffic to the live site. The api image was
loaded with `docker save --platform linux/arm64` + `k3d image import <file>`
as `deploy/k8s/EXPLAINER.md` documents. The web Deployment was deleted after
applying the overlay (not needed to watch the api, and not built).

1. **Render and schema check:** `kubectl kustomize deploy/observability |
   kubeconform -strict -kubernetes-version 1.35.0` → `Valid: 16, Invalid: 0`.
2. **Rule checks** (promtool from `prom/prometheus:v3.5.0`):
   `check config` passed for both configs, `check rules` found 15 rules,
   `test rules rules.test.yml` → `SUCCESS`.
3. **All three targets up** with the token from the Secret:
   ```
   {"job":"kube-state-metrics","health":"up","lastError":""}
   {"job":"potluck-api","pod":"api-54cdbfdc6f-grxpz","health":"up","lastError":""}
   {"job":"prometheus","health":"up","lastError":""}
   ```
4. **Dashboard provisioned from the repo:** Grafana's search API returned
   folder `PotLuck` containing `PotLuck API` (uid `potluck-api`).
5. **Live data.** A shell loop sent light traffic through the Ingress
   (`localhost:8088`): per round 8× `/api/health`, 1× `/api/health?db=1`,
   1× `/api/friends` (401, no token), 1× `/api/play/pack` (401), and
   1× `/api/content/modules` (500 — the throwaway database has no schema,
   which exercises the error and exception panels). Every one of the
   dashboard's 20 data panels was then queried through Grafana's own
   datasource API: **20/20 returned data**
   (`local-proof/panel-check.txt`). Highlights, as observed:
   - req/s by route: `/api/health` 0.5133, each of the other three 0.0533;
   - 5xx share max 7.92%, 4xx share max 15.84% — exactly 1:2, matching one
     500 route and two 401 routes per round;
   - unhandled exceptions by class: `UndefinedTable` only;
   - p50 2.5ms, p95 4.75ms, p99 4.95ms; api RSS 78.1 MiB;
   - HPA panel: current 1, desired 1, min 1, max 4; CPU 1–17% of request
     against the 70% target.
6. **Screenshot:** `local-proof/dashboard.png` (last 2 hours, 5m window).

**Caveat on the screenshot, stated plainly:** the laptop was on battery and
repeatedly entered system sleep during the session, so the graphs show short
islands of data separated by gaps — those gaps are the machine asleep, not
the API or Prometheus failing. The "Top slow routes" table reads "No data"
because it is an instant query over the last 5 minutes and the traffic loop
had stopped by the time the screenshot was taken; the same query returned
data in step 5 (range query). For the screenshot only, anonymous Viewer
access was switched on with `kubectl set env` and switched off again
afterwards; it is not in the manifests.

Torn down afterwards: `k3d cluster delete potluck`, built image removed.

## What is not done

- **No autoscaling under load was watched here.** The HPA was at 1 replica
  throughout; scale-up under real load is #21's job, and #21's measurements
  could not be taken in this session (laptop on battery, falling to 10%,
  with repeated sleep).
- **No Alertmanager.** Alerts evaluate in Prometheus (visible on its Alerts
  page) but notify nobody.
- **No Ingress deny for `/api/metrics`.** The token remains the guard, per
  the metrics contract.
- **CI does not render this folder.** `.github/workflows/k8s.yml` validates
  `deploy/k8s` only; adding `kubectl kustomize deploy/observability |
  kubeconform` and the promtool checks there is outside this issue's owned
  paths and needs a comment on #20 first.
- **The alert thresholds are still starting points** until #21 produces a
  measured p95.
