# Committed load-test runs

One directory per scenario per measured run, as written by `loadtest/measure.sh`:
`<UTC stamp>-<scenario>/{summary.json, summary.meta.json, summary.md, *.svg,
hpa.tsv, prometheus.json, replicas.svg}`, plus `<UTC stamp>-environment.md`
for the whole window.

Recorded: `20261225T064829Z-{health,drill,play}` (2026-12-25, commit
`e43f2ea`, local k3d on a laptop). Headline, tables and caveats are in
[`../README.md`](../README.md). Smoke and dry runs do not belong here; they
go to `loadtest/results/scratch/` (git-ignored), which `measure.sh --dry` does.
