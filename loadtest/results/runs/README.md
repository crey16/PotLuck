# Committed load-test runs

One directory per scenario per measured run, as written by `loadtest/measure.sh`:
`<UTC stamp>-<scenario>/{summary.json, summary.meta.json, summary.md, *.svg,
hpa.tsv, prometheus.json, replicas.svg}`, plus `<UTC stamp>-environment.md`
for the whole window.

Recorded: `20261225T064829Z-{health,drill,play}` (2026-12-25, commit
`e43f2ea`, local k3d on a laptop). Headline, tables and caveats are in
[`../README.md`](../README.md).

Recorded for #45 (the play solve cache, 6 → 32 entries), `play` only, same
levels: `20261225T182022Z-play` (before: `main`'s image, cache 6, 25-flop
fixture), `20261225T183606Z-play` (after: #71's image, cache 32, 25 flops) and
`20261225T185234Z-play` (control: cache 32, 6-flop fixture), each with its
`<stamp>-environment.md`. Tables in [`../README.md`](../README.md#play-cache-beforeafter-45). Smoke and dry runs do not belong here; they
go to `loadtest/results/scratch/` (git-ignored), which `measure.sh --dry` does.
