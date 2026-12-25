# Committed load-test runs

One directory per scenario per measured run, as written by `loadtest/measure.sh`:
`<UTC stamp>-<scenario>/{summary.json, summary.meta.json, summary.md, *.svg,
hpa.tsv, prometheus.json, replicas.svg}`, plus `<UTC stamp>-environment.md`
for the whole window.

No run is recorded yet (2026-12-25): the 1-VU dry run passed, and the measured
run on the local k3d cluster waits for a quiet window on AC power. It needs no
Supabase project — the cluster's throwaway Postgres and stand-in issuer are
enough. Smoke and dry runs do not belong here; they go to
`loadtest/results/scratch/` (git-ignored), which `measure.sh --dry` does.
