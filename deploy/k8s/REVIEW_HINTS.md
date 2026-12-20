# Review hints — finishing the k8s manifests (#7)

Things to check when filling in the `TODO(human)` markers. Each one is a
failure that renders, validates and applies cleanly, then breaks in
production.

**Probes that touch the database cause cascading restarts.**
Liveness must never call `/api/health?db=1`. One Supabase blip fails every
pod's liveness at once, they all restart, and on recovery they all reconnect
to the pooler together. Liveness = "is this process wedged?", nothing more.
Make liveness looser than readiness, and use a `startupProbe` for boot
instead of a long `initialDelaySeconds`.

**An HPA without `resources.requests` does nothing.**
CPU utilisation is computed as a percentage *of the request*. With no
request the HPA reports `<unknown>` and never scales — and `kubectl get hpa`
is the only place that says so. Also: an `autoscaling/v2` HPA with no
`metrics` silently defaults to 80% CPU.

**Don't set `replicas` on a Deployment the HPA owns.**
Every `kubectl apply` resets the count to the manifest value, then the HPA
corrects it — a sawtooth on every deploy. Remove `replicas` once the HPA
exists.

**`maxReplicas` × connections per pod must fit the Supabase pooler.**
Each api pod holds up to `workers × max_size` = 2 pooler connections today
(`api/db.py`). `(maxReplicas + maxSurge) × 2` plus everything else on the same
project (Vercel functions, migrations, SQL editor) must stay under the
project's max client connections — read it from the dashboard. Past ~15
in-flight transactions (the backend pool) more pods only add queueing.
Never point load at the free-tier prod project.

**Secrets: env vars vs mounted files.**
Env (`secretKeyRef`) is simplest and what the app reads today, but values
show up in `kubectl describe`-adjacent tooling, crash dumps and child
processes, and a rotated Secret only reaches the pod on restart. Mounted
files update in place (eventually) and are not inherited by child processes,
but the app would need to read a file. Whichever you pick: no secret in git,
in a `secretGenerator` literal, or in a web build arg; `SUPABASE_SERVICE_ROLE_KEY`
only ever on the server side.

**Image tags: never `latest`.**
A mutable tag makes rollouts irreproducible, `rollout undo` meaningless, and
two nodes can run different code under the same tag. Use a git-SHA tag or a
digest. CI rejects untagged and `:latest` images.

**PodDisruptionBudget, once `minReplicas ≥ 2`.**
Without one, a node upgrade (Autopilot does these on its own schedule) can
evict every replica at once. `maxUnavailable: 1` per Deployment is the usual
start. A PDB with `minAvailable` equal to the replica count blocks node drains
forever — don't.

**Graceful shutdown for uvicorn and Next.**
On delete, the pod gets SIGTERM while the endpoint is still being removed from
the Service/LB — requests keep arriving for a few seconds. Add a `preStop`
sleep — the built-in `lifecycle.preStop.sleep` action (k8s ≥ 1.30) needs no
shell; `exec: ["sleep", "5"]` also works since both slim base images ship
`sleep` — so deregistration happens first. uvicorn then
finishes in-flight requests; `terminationGracePeriodSeconds` must exceed
preStop + the slowest request or the kubelet SIGKILLs mid-response.

**Ingress timeouts vs the API's.**
The LB/Ingress backend timeout must exceed the API's internal worst case
(psycopg pool waits up to 30s for a connection), or clients get the LB's
502/504 instead of the API's 503. That race is exactly what PR #27 hit through
the Next proxy.

**The web image and the ConfigMap must describe the same Supabase project.**
`NEXT_PUBLIC_*` is baked into the browser bundle at build time and read again
at runtime from `potluck-public`. If they differ, the browser signs in to one
project and the server validates against another — sign-in "works" and every
server-rendered page treats the user as logged out.

**`PERF_LOG` must be explicit.**
Outside Vercel, `api/observability.py` sees no `VERCEL_ENV` and assumes
development: one log line per request unless `PERF_LOG=0`.

**`/api/metrics` must not be public.**
With `/api` routed straight to the api Service, anything #10 adds under
`/api/` is internet-reachable unless the Ingress, a separate port, or a token
says otherwise.

**Pod Security `restricted` is enforced on the namespace.**
Any container you add (sidecars, debug pods, workers) must run non-root,
drop all capabilities and set a seccomp profile, or admission rejects it.
