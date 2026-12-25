# PotLuck on Kubernetes — a plain-English explainer

Issue #7. This folder runs PotLuck on Kubernetes, with autoscaling. It was
**built with AI coding agents**, like the rest of this repo; nobody
hand-wrote it. `DESIGN.md` is the longer technical analysis; this file is
the version you can read without knowing Kubernetes.

## Why Kubernetes at all?

Honestly: PotLuck does not need it. The live app runs on **Vercel**, and
Vercel stays production. Nothing here changes that deploy.

This is an **alternate deployment target** and a learning / portfolio
piece. It answers "could this app run on infrastructure we control, and
scale itself under load?" with working files and a recorded demo, instead
of a claim. It also gives the metrics work (#10, #20) and the load test
(#21) a place where long-lived servers exist. On Vercel every request may
land on a fresh, short-lived function, so per-server metrics mean little.

## The vocabulary, one line each

- **Container image**: a packaged, runnable copy of one program with
  everything it needs. PotLuck has two: `web` (the Next.js site) and `api`
  (the Python FastAPI server). Both are built from `docker/*.Dockerfile`.
- **Cluster**: a group of machines that Kubernetes treats as one big
  computer.
- **Node**: one machine in the cluster.
- **Pod**: one running copy of a container, the smallest thing Kubernetes
  starts and stops.
- **Deployment**: a standing order like "keep N healthy pods of the api
  running, and replace them gradually when the image changes".
- **Service**: a stable internal name and address (`api:8000`, `web:3000`)
  that spreads traffic across whichever pods are currently healthy.
- **Ingress**: the front door. It is a set of routing rules: `/api/...` goes
  to the api Service, everything else to web.
- **Ingress controller**: the program that actually carries out those rules.
  Here that is Traefik.
- **Namespace**: a named folder inside the cluster. Everything here lives in
  `potluck`.
- **ConfigMap**: a list of non-secret settings handed to pods as
  environment variables.
- **Secret**: the same thing, for sensitive values. Kubernetes keeps these
  apart and limits who can read them.
- **Probe**: a health check Kubernetes runs against each pod. There are
  three kinds: *startup* (has it finished booting?), *readiness* (should it
  get traffic right now?) and *liveness* (is it stuck and needing a
  restart?).
- **Requests / limits**: a pod's *request* is the CPU and memory it reserves
  on a node. Its *limit* is the most it may use.
- **HorizontalPodAutoscaler (HPA)**: the autoscaler. It watches a number
  (here, CPU use) and adds or removes pods to keep that number near a
  target.
- **metrics-server**: the small cluster add-on that measures each pod's CPU
  and memory and reports them to the HPA.
- **PodDisruptionBudget (PDB)**: a rule like "during planned maintenance,
  never take down more than one api pod at a time".
- **kustomize**: a tool, built into `kubectl`, that takes shared base files
  and applies small per-environment changes ("overlays") to them.
- **Overlay**: one environment's set of changes. Here there are two: `local`
  (a laptop) and `cloud`.

## What runs where

```mermaid
flowchart LR
  browser([Browser])
  subgraph cluster["Kubernetes cluster — namespace potluck"]
    ingress["Ingress (Traefik)"]
    websvc["Service web:3000"]
    apisvc["Service api:8000"]
    subgraph webdep["Deployment web (HPA: 1–3 local, 2–6 cloud)"]
      web1["pod: Next.js"]
    end
    subgraph apidep["Deployment api (HPA: 1–4 local, 2–8 cloud)"]
      api1["pod: FastAPI"]
    end
    pg[("postgres pod<br/>LOCAL ONLY, throwaway")]
    cfg[/"ConfigMap potluck-public"/]
    sec[/"Secret potluck-api<br/>(created by hand, not in git)"/]
    ms["metrics-server"]
    hpa["HPAs"]
  end
  supa[("Supabase<br/>(cloud overlay only,<br/>never production for tests)")]

  browser --> ingress
  ingress -- "/api/*" --> apisvc --> api1
  ingress -- "everything else" --> websvc --> web1
  cfg -.-> web1
  cfg -.-> api1
  sec -.-> api1
  api1 -- "DATABASE_URL (local)" --> pg
  api1 -. "DATABASE_URL (cloud)" .-> supa
  browser -. "sign-in, Realtime (cloud)" .-> supa
  ms --> hpa
  hpa -. "adds/removes pods" .-> apidep
  hpa -. "adds/removes pods" .-> webdep
```

## The files

| File | What it is |
|---|---|
| `base/` | The environment-neutral setup: namespace, both Deployments, Services, Ingress, HPAs, PDBs, public ConfigMap. Production-shaped numbers. |
| `overlays/local/` | Laptop changes: locally built images, placeholder Supabase values, a throwaway Postgres, smaller autoscaling bounds, `create-secrets.sh`. |
| `overlays/cloud/` | Cloud changes: registry images, public host + TLS. Contains `REPLACE-ME` values that only a real cloud setup can fill in. |
| `local-proof/loadgen.yaml` | The synthetic-load pod used for the autoscaling demo. It is not part of any overlay. |
| `.github/workflows/k8s.yml` | CI. It renders both overlays and checks every object against the official Kubernetes schemas. |

## Each choice, why, and what else was considered

### kustomize, not Helm

**Chosen:** kustomize. The files are plain Kubernetes YAML, and the
overlays are short lists of changes on top. It is built into `kubectl`
(`kubectl apply -k`), so there is nothing extra to install.
**Alternatives:** *Helm* turns manifests into templates with variables.
That pays off when strangers install your app with many options. Here it
would only add a templating language between the reader and the YAML.
*Plain YAML copied once per environment* drifts: one environment gets
fixed and the other does not.

### Local cluster: k3d

**Chosen:** k3d, which runs a small Kubernetes distribution (k3s) inside
Docker. It ships Traefik and metrics-server already installed, so the
proof needed no extra installs.
**Alternatives:** *kind* is the other common choice. It installs neither an
Ingress controller nor metrics-server, so both would be extra steps. *Docker
Desktop Kubernetes* and *minikube* work too, but they are heavier and less
scriptable.

### Ingress controller: Traefik, with `/api` routed straight to the api

**Chosen:** a standard `Ingress` object, handled by Traefik in both
overlays. `/api/*` goes directly to the api, which means one network hop
instead of two. It also lets the API's own error codes reach the browser:
in the earlier container work (PR #27), going through Next's built-in
forwarder turned the API's 503 into a 500. Traefik sets no response timeout
by default, so the API's own 30-second database wait is the timeout that
fires.
**Alternatives:** *ingress-nginx* is retired (end of maintenance March
2026), so a new setup should not start on it. *The cloud provider's own load
balancer* (GKE, AWS ALB) ties the files to one provider and needs
provider-specific extra objects. *Gateway API* is the newer standard, but
its objects are add-ons that CI would need extra schemas to check. It is
the natural next step. *Sending everything to web* and letting Next
forward `/api` works with no controller at all. It is still available for
debugging (`kubectl port-forward svc/web`), and the proof below exercises
it.

### Autoscaling: CPU at 70% of the request

**Chosen:** both HPAs scale on average CPU, targeting 70% of each pod's CPU
request (100m, which is a tenth of a CPU core).

- **Why CPU:** metrics-server is the only thing it needs, and every
  Kubernetes cluster has one or can add it. Nothing else has to be built
  first.
- **Why 70% and not the default 80%:** a new pod takes a few seconds to
  start and pass its checks. Scaling a little early covers that gap.
- **Bounds:** in the cloud base the api runs 2–8 pods and web runs 2–6.
  Locally they run 1–4 and 1–3.
  - **The api's ceiling of 8 is a database decision.** Each api pod holds
    up to 2 database connections, and the Supabase pooler can only run
    about 15 transactions at once. Past roughly 8 pods, more pods only make
    requests queue.
  - **The floor of 2 in the cloud** means a restart or a node upgrade never
    leaves zero pods serving.
- **Behaviour:**
  - *Scaling up* reacts immediately. Each 30 seconds it may at most double
    the pod count, or add 2 pods, whichever is more.
  - *Scaling down* waits until load has been low for 5 minutes (60 seconds
    locally, so the demo fits in a few minutes). It then removes one pod per
    minute, so bursty traffic does not cause flapping.

**Known weakness, stated plainly:** the api mostly waits on the database
rather than computing. Requests can pile up while CPU stays low.
**Alternatives:**
- *Requests per second, or requests currently in flight* (the metrics
  contract already exports `potluck_http_requests_in_progress`) would track
  that better. Both need Prometheus plus an adapter, which is #20's job.
  This is the planned upgrade.
- *p95 latency* tracks user experience most closely, but it rises for
  reasons more pods cannot fix, such as a slow database. Scaling on it can
  make things worse.
- *KEDA* adds scale-to-zero and queue-based triggers. That suits the future
  solver workers (#3), not a web tier.
- *Memory* is a poor signal: it does not fall again after scaling out.
- *A fixed number of web pods with no HPA* was considered. Web scales here
  anyway, because server rendering really does use CPU.

### Requests and limits

**Chosen:**

| | CPU request | CPU limit | Memory request | Memory limit |
|---|---|---|---|---|
| api | 100m | none | 192Mi | 384Mi |
| web | 100m | none | 128Mi | 512Mi |

**Why:** the numbers come from measurements on the local cluster (see the
proof below).

- **CPU:** idle use was 4–7m, which is 0.4–0.7% of one core.
- **Memory:** api used about 53Mi and web about 62Mi at idle. The memory
  request started at roughly twice that (128Mi for both), and the limit
  leaves room for spikes. A pod that passes its memory limit is killed and
  restarted, which is better than it slowly starving its neighbours.
- **api memory, raised to 192Mi (#74):** since #45 the api caches every
  solve file in the pack, so a warm pod holds more than an idle one. The
  load test measured a peak of 196 MiB per pod at 100 virtual users
  (`loadtest/results/README.md`, "play cache: before/after"). The request
  now matches a warm pod, so the scheduler reserves what the pod really
  uses. The 384Mi limit is unchanged. On the local cluster, 4 api pods (plus
  1 during a rollout) now reserve 960Mi; with web, Postgres, the
  observability stack and k3s's own pods that is about 2 GiB of the
  7.75 GiB Docker VM, so it still fits on one node.
- **CPU request:** it is what the HPA's 70% is measured against, so 100m
  means "scale when a pod averages 70m".
- **No CPU limit:** on purpose. A CPU limit makes Linux pause the program
  when it hits the cap ("throttling"). That shows up as random slow
  requests that look like an app bug.

**Alternatives:**
- *Larger requests* would reserve more than the app uses. On per-pod-billed
  clouds (GKE Autopilot) that is money spent on idle capacity.
- *Setting requests equal to limits* (the "Guaranteed" class) gives the
  most predictable performance, but costs the most.

These were starting values. #21's load test checked them under load; the
api memory request was raised from 128Mi after #45's measurements (#74).

### Probes

**Chosen:**

| | api checks | web checks | How often | Failures before acting |
|---|---|---|---|---|
| Startup | `/api/health` | `/offline` | every 2s | 30 (up to 60s to boot) |
| Readiness | `/api/health` | `/offline` | every 5s | 2 (out of rotation after ~10s) |
| Liveness | `/api/health` | `/offline` | every 10s | 3 (restart after ~30s) |

**Why:**
- `/api/health` with no `?db=1` answers without touching the database.
  `/offline` is a static public page.
- Liveness deliberately **never checks the database**. If Supabase hiccups,
  a database check would fail on every pod at once. Kubernetes would then
  restart all of them, turning a small blip into a full outage. A restart
  cannot fix a database.
- Liveness is looser than readiness, so a pod that is just busy is taken out
  of rotation long before anything kills it.

**Alternatives:**
- *Readiness with `?db=1`* would pull every pod out at once during a
  database outage. Users would get a blank error from the load balancer
  instead of the API's own clear 503.
- *A long `initialDelaySeconds` instead of a startup probe* would make
  every boot wait the worst-case time.

### Rollouts and shutdown

**Chosen:**
- **Rollouts:** add one new pod before removing an old one
  (`maxSurge: 1`), and never drop below the current count
  (`maxUnavailable: 0`).
- **Shutdown:** each pod waits 5 seconds before it starts shutting down
  (`preStop` sleep), so the Service stops sending it traffic first.
  Kubernetes allows the api 45 seconds in total to finish: the 5-second
  wait, plus the API's 30-second worst case, plus margin. Web gets 30
  seconds.
- **No replica count on the Deployments:** the HPA owns that number. If the
  Deployments also set one, every deploy would reset it.

**Alternatives:**
- *A percentage surge* (the default is 25%) is less predictable.
- Surge pods also hold database connections, so one at a time is the
  careful choice.

### Secrets

**Chosen:** the Secrets are created by hand with `kubectl create secret`,
outside git. The manifests only *refer* to them by name:

| Secret | Keys | Used by | Required? |
|---|---|---|---|
| `potluck-api` | `DATABASE_URL`, `METRICS_TOKEN` | api | yes. The pod will not start without it, which is the loud failure we want. |
| `potluck-web` | `SUPABASE_SERVICE_ROLE_KEY` | web | no. It turns on an optional cache, and the pod starts without it. |

**Locally:** `overlays/local/create-secrets.sh` generates random,
throwaway values on the spot. It refuses to run unless `kubectl` points at
a local cluster.

**On a cloud cluster:**

```sh
# values typed or pasted from a password manager — never from a file in the repo
kubectl -n potluck create secret generic potluck-api \
  --from-literal=DATABASE_URL='postgresql://...pooler...:6543/postgres' \
  --from-literal=METRICS_TOKEN="$(openssl rand -hex 32)"
# optional
kubectl -n potluck create secret generic potluck-web \
  --from-literal=SUPABASE_SERVICE_ROLE_KEY='...'
```

`METRICS_TOKEN` guards `/api/metrics`. Without the token, that path answers
401 or 403 (infra/metrics-contract.md). #20's Prometheus will read the
same Secret.

**Alternatives:**
- *Sealed Secrets* stores encrypted secrets in git. The encryption is tied
  to one cluster: rebuild the cluster and every secret has to be encrypted
  again.
- *External Secrets Operator* plus a cloud secret manager is how a larger
  team would do it. It means one more operator and cloud permissions to
  wire up, which is the upgrade path once a cloud cluster exists.
- *Values in git, base64-encoded*: never. Base64 is an encoding, not
  encryption.

### Safety rails that were already in place, kept

- **Pod Security `restricted` on the namespace:** Kubernetes rejects any pod
  that runs as root, can gain privileges or keeps Linux capabilities. The
  proof shows a rejection below.
- **Read-only container filesystems:**
  - the api writes only to `/tmp`;
  - web writes only to `/tmp` and Next's cache folder.
- **CI refuses images tagged `latest` or with no tag.** A rollback has to
  mean something.

## The local proof

Everything below was run on 2026-12-23 against a throwaway k3d cluster
**on the laptop only**. It used no production database, no Supabase and no
traffic to the live site. Output is copied as observed. Long lines are cut
where marked `…`.

### 1. Build the images, with placeholder public settings

```sh
docker build -f docker/api.Dockerfile -t potluck-api:k8s-local .
docker build -f docker/web.Dockerfile -t potluck-web:k8s-local \
  --build-arg NEXT_PUBLIC_SUPABASE_URL=https://placeholder.supabase.invalid \
  --build-arg NEXT_PUBLIC_SUPABASE_ANON_KEY=placeholder-anon-key \
  --build-arg NEXT_PUBLIC_SITE_URL=http://localhost:8088 .
```

Both builds finished, with no changes to either Dockerfile. `.invalid` is a
domain reserved so that it can never exist. The tag is `k8s-local` and not
compose's `:local`, because the compose images may carry a real project's
settings.

### 2. Create the cluster and load the images

```sh
k3d cluster create potluck --image rancher/k3s:v1.35.5-k3s1 -p "8088:80@loadbalancer" --wait
docker save --platform linux/arm64 potluck-api:k8s-local -o api.tar   # linux/amd64 on Intel
docker save --platform linux/arm64 potluck-web:k8s-local -o web.tar
k3d image import api.tar web.tar -c potluck
```

```
NAME                   STATUS   ROLES           AGE   VERSION
k3d-potluck-server-0   Ready    control-plane   9s    v1.35.5+k3s1
```

**Snag found here:** `k3d image import potluck-api:k8s-local` reported
success, but the pods then failed with `ErrImagePull … pull access denied`.
Docker's newer image store adds extra "attestation" records to images,
which the direct import silently skips. Saving one platform to a file
first, then importing the file, fixed it. The overlay's comments now say so.

### 3. Apply the local overlay, then create the secrets

```sh
kubectl apply -k deploy/k8s/overlays/local
```

```
namespace/potluck created
configmap/potluck-public-544g68k9tf created
service/api created
service/web created
service/postgres created
deployment.apps/api created
deployment.apps/web created
deployment.apps/postgres created
poddisruptionbudget.policy/api created
poddisruptionbudget.policy/web created
horizontalpodautoscaler.autoscaling/api created
horizontalpodautoscaler.autoscaling/web created
ingress.networking.k8s.io/potluck created
```

**Second snag found here:** the first apply put the throwaway Postgres in
the `default` namespace. kustomize only applies the base's `namespace:` to
the base's own files, so the local overlay now sets `namespace: potluck`
itself. The stray objects were deleted.

Before the secrets existed, the api and postgres pods refused to start.
That is the intended loud failure:

```
api-54cdbfdc6f-8mwcr        0/1     CreateContainerConfigError   0          8s
postgres-6fdbfc8c95-k7zkz   0/1     CreateContainerConfigError   0          22s
…  Warning  Failed  kubelet  Error: secret "potluck-api" not found
```

```sh
deploy/k8s/overlays/local/create-secrets.sh
kubectl -n potluck wait --for=condition=Ready pod --all --timeout=180s
```

```
secret/potluck-local-postgres created
secret/potluck-api created
pod/api-54cdbfdc6f-8mwcr condition met
pod/postgres-6fdbfc8c95-k7zkz condition met
pod/web-cd75f4d5c-gnqf2 condition met

NAME                        READY   STATUS    RESTARTS   AGE
api-54cdbfdc6f-8mwcr        1/1     Running   0          17s
postgres-6fdbfc8c95-k7zkz   1/1     Running   0          31s
web-cd75f4d5c-gnqf2         1/1     Running   0          73s
```

Boot time, from container start to Ready: **api 2s** (00:33:37 → 00:33:39),
**web 2s** (00:33:07 → 00:33:09), postgres 1s.

### 4. Traffic through the Ingress (host port 8088 → Traefik)

```
$ curl -s -w " HTTP %{http_code}\n" http://localhost:8088/api/health
{"status":"ok"} HTTP 200
$ curl -s -w " HTTP %{http_code}\n" "http://localhost:8088/api/health?db=1"
{"status":"ok","db":"ok"} HTTP 200
$ curl -s -o /dev/null -w "HTTP %{http_code} %{content_type}\n" http://localhost:8088/offline
HTTP 200 text/html; charset=utf-8
$ curl -s -o /dev/null -w "HTTP %{http_code} -> %{redirect_url}\n" http://localhost:8088/
HTTP 307 -> http://localhost:8088/login?next=%2F
$ curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:8088/login
HTTP 200
```

- **`/api/health`** is answered by the api through the Ingress.
- **`?db=1` returning `"db":"ok"`** proves the whole secret chain: the
  Secret, then `DATABASE_URL`, then the throwaway Postgres.
- **The web container is serving:**
  - `/offline` returned HTML whose `<title>` is `Offline — PotLuck`;
  - `/` redirects a signed-out visitor to `/login`, exactly as the app does
    on Vercel;
  - `/login` renders.

The fallback route, with Next forwarding `/api` to the api Service by name,
also works:

```
$ kubectl -n potluck port-forward svc/web 3399:3000 &
$ curl -s -w " HTTP %{http_code}\n" http://localhost:3399/api/health
{"status":"ok"} HTTP 200
```

### 5. `/api/metrics` is exposed in-cluster, and guarded by the token

```
$ curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:8088/api/metrics   # no token
HTTP 401
$ curl -s -o /dev/null -w "HTTP %{http_code}\n" -H "Authorization: Bearer wrong" http://localhost:8088/api/metrics
HTTP 403
$ TOKEN=$(kubectl -n potluck get secret potluck-api -o jsonpath='{.data.METRICS_TOKEN}' | base64 -d)
$ curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8088/api/metrics | grep -E "^potluck_http_requests_total|^process_resident"
process_resident_memory_bytes 8.097792e+07
potluck_http_requests_total{method="GET",route="/api/health",status_class="2xx"} 6.0
potluck_http_requests_total{method="GET",route="/api/metrics",status_class="4xx"} 2.0
```

The pods also carry `prometheus.io/scrape|port|path` annotations, so #20's
Prometheus can find them. No Prometheus or Grafana was installed here.

### 6. Pod Security is really enforced

```
$ kubectl -n potluck run psa-check --image=busybox:1.37 --restart=Never -- true
Error from server (Forbidden): pods "psa-check" is forbidden: violates PodSecurity "restricted:latest":
allowPrivilegeEscalation != false …, unrestricted capabilities …, runAsNonRoot != true …
```

### 7. The HPA reads metrics

Idle, about a minute after start:

```
$ kubectl -n potluck get hpa
NAME   REFERENCE        TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
api    Deployment/api   cpu: 4%/70%   1         4         1          2m16s
web    Deployment/web   cpu: 6%/70%   1         3         1          2m16s
$ kubectl -n potluck top pods
NAME                        CPU(cores)   MEMORY(bytes)
api-54cdbfdc6f-8mwcr        4m           53Mi
postgres-6fdbfc8c95-k7zkz   7m           48Mi
web-cd75f4d5c-gnqf2         6m           62Mi
```

For roughly the first 90 seconds after the HPA was created, it showed
`cpu: <unknown>/70%`, logging `FailedGetResourceMetric … no metrics
returned`. That is normal: metrics-server needs a minute of samples from a
new pod.

### 8. Scale-up and scale-down under synthetic load

`local-proof/loadgen.yaml` starts one in-cluster pod. It runs 8 shell loops
that request `http://api:8000/api/health` for 120 seconds and then exit.
The load stayed inside the laptop cluster. The HPA was sampled every 15
seconds:

```
== before 00:35:08
api   Deployment/api   cpu: 4%/70%   1     4     1     2m42s
pod/loadgen created
t+15s  cpu: 4%/70%    replicas=1 loadgen=Running
t+30s  cpu: 205%/70%  replicas=1 loadgen=Running
t+45s  cpu: 1072%/70% replicas=3 loadgen=Running
t+60s  cpu: 537%/70%  replicas=3 loadgen=Running
t+75s  cpu: 2%/70%    replicas=4 loadgen=Running
t+90s  cpu: 6%/70%    replicas=4 loadgen=Running
t+105s cpu: 255%/70%  replicas=4 loadgen=Running
t+121s cpu: 407%/70%  replicas=4 loadgen=Running
t+136s cpu: 15%/70%   replicas=4 loadgen=Succeeded
…
t+181s cpu: 4%/70%    replicas=4
t+196s cpu: 4%/70%    replicas=3
t+256s cpu: 4%/70%    replicas=2
t+317s cpu: 4%/70%    replicas=1
…
== after 00:42:42
api   Deployment/api   cpu: 4%/70%   1     4     1     10m
```

The HPA's own event log:

```
Normal  SuccessfulRescale  New size: 3; reason: cpu resource utilization (percentage of request) above target
Normal  SuccessfulRescale  New size: 4; reason: cpu resource utilization (percentage of request) above target
Normal  SuccessfulRescale  New size: 3; reason: All metrics below target
Normal  SuccessfulRescale  New size: 2; reason: All metrics below target
Normal  SuccessfulRescale  New size: 1; reason: All metrics below target
```

**Before: 1 api pod. Peak: 4** (the local maximum), reached within about 75
seconds. **After: back to 1**, one pod per minute, starting about a minute
after the load stopped. That is the configured 60-second window and
one-pod-per-minute policy.

- **Why it jumped from 1 to 3:** the scale-up policy allows +2 pods per
  30 seconds.
- **Why CPU went above 100%:** the api has no CPU limit, and utilisation is
  measured against the 100m request, not against a cap.
- **The dips to 2–6% mid-run were the load generator, not the api.** Its
  log ends with `wget: can't connect to remote host (10.43.139.56): Cannot
  assign requested address`. Opening a new connection per request used up
  the load pod's local network ports, so it stalled in bursts. The scaling
  result stands, but this is a crude load generator, and #21 should use a
  real one (k6).

A configuration rollout was also exercised: lowering web's memory request
re-applied cleanly. A new web pod came up and passed readiness before the
old one terminated (`deployment "web" successfully rolled out`).

### 9. Static checks and tests (the same ones CI runs)

```
$ kubectl kustomize deploy/k8s/overlays/local | kubeconform -strict -summary -kubernetes-version 1.35.0 -
Summary: 13 resources found … Valid: 13, Invalid: 0, Errors: 0, Skipped: 0
$ kubectl kustomize deploy/k8s/overlays/cloud | kubeconform -strict -summary -kubernetes-version 1.35.0 -
Summary: 11 resources found … Valid: 11, Invalid: 0, Errors: 0, Skipped: 0
$ actionlint .github/workflows/k8s.yml      # no output = pass
```

The image-tag check passes for both overlays, and the workflow now
validates against Kubernetes 1.35, the version the proof ran on.

### 10. Teardown

```sh
k3d cluster delete potluck
docker image rm potluck-api:k8s-local potluck-web:k8s-local busybox:1.37
```

## What is not done

- **No cloud cluster exists.** The cloud overlay renders and validates, but
  it has never been applied anywhere. Still to choose: a provider (DESIGN.md
  §8 compares them with rough costs), a domain, and a non-production
  Supabase project. Its `REPLACE-ME` values stay until then.
- **No image push.** Nothing builds images and pushes them to ghcr.io yet.
  That needs a workflow outside this issue's files.
- **Sign-in does not work on the local cluster.** By design there is no
  Supabase project behind it. Public pages, the API's database-free routes
  and the throwaway-database check all work. Anything behind login does
  not.
- **Autoscaling uses CPU only.** Scaling on requests in flight waits for
  #20's Prometheus and an adapter.
- **No Ingress-level block on `/api/metrics`.** The token is the guard,
  per the metrics contract. A Traefik `Middleware` deny would add a second
  layer, but it needs a Traefik-specific object (and its schema in CI), so
  it is left to #20.
- **The resource numbers are starting points.** They come from idle
  measurements and one crude load run. #21's load test should replace them.
- **TLS is configured but not exercised.** The cloud overlay asks
  cert-manager for a certificate, and no cert-manager has run against it.
- **The web tier's HPA was not load-tested.** It read metrics (6% at idle);
  only the api was pushed through a scale cycle.
