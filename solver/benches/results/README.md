# Queue benchmark results (issue #4)

`python -m infra.jobqueue.benchmark` writes one JSON file here per run:
`queue-<UTC time>.json` (workload A, the fixture) or
`queue-<UTC time>-production.json` (workload B). Each file records the
machine, git SHA, binary sha256, `solver_version`, the checks that were
applied, and every run's makespan, flops/hour, per-flop solve time, peak RSS,
load average and swap.

Only files from a real quiet-window run are committed. Numbers in
`solver/PROFILING.md` are quoted from these files and from nowhere else.
Stub or smoke runs (`--binary tests/stub_root_ev`) go to `--results-dir`
somewhere else and are never committed.
