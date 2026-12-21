# Committed load-test runs

One directory per run, as written by `loadtest/run.sh`:
`<UTC stamp>-<scenario>/{summary.json, summary.meta.json, summary.md, *.svg}`.

Empty on purpose. No run has been recorded yet: #21's numbers need the
Kubernetes deployment (#7) backed by a **separate** Supabase project with
provisioned test accounts. Smoke runs against a laptop do not belong here —
write them to `loadtest/results/scratch/` (git-ignored) with `OUT_DIR=`.
