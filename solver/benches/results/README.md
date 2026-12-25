# Queue benchmark results (issue #4)

`python -m infra.jobqueue.benchmark` writes one JSON file here per run:
`queue-<UTC time>.json` (workload A, the fixture) or
`queue-<UTC time>-production.json` (workload B). Each file records the
machine, git SHA, binary sha256, `solver_version`, the checks that were
applied, and every run's makespan, flops/hour, per-flop solve time, peak RSS,
load average and swap.

Re-print a file's summary table (all-runs median beside the clean-only
mean ± sd) without re-running anything:
`python -m infra.jobqueue.benchmark --summarize solver/benches/results/<file>.json`.

Only files from a real measurement run are committed, unmodified. A run
whose arms were marked CONTAMINATED may still be committed if every arm ran
under the same conditions; the write-up must say so, as
`queue-20261225T073546Z.json` (PROFILING.md §8) does. Numbers in
`solver/PROFILING.md` are quoted from these files and from nowhere else.
Stub or smoke runs (`--binary tests/stub_root_ev`) go to `--results-dir`
somewhere else and are never committed.
