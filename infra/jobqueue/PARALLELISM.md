# Running several solves at once (issue #4)

A plain-English write-up of what was built for #4, why it was built this way,
and what else was considered. It is written for the repo owner, who doesn't
write code.

> The solving engine is `b-inary/postflop-solver` (AGPL-3.0), used unmodified as a git dependency. Everything else here, including the `solver/src` glue, the job queue, this parallelism, the benchmarks and these documents, was written by AI coding agents and reviewed through CI. None of it was hand-written by the repo owner.

---

## 1. What was built

**Before:** `python -m infra.jobqueue work` started one worker by default.
A worker solves one flop at a time, and the solver used every core for that
one flop.

**Now:** `work` works out how many solves the machine can hold in memory and
starts that many workers. It also tells each solve how many cores to use, so
the workers share the machine instead of fighting over it.

The rule, in one line:

```
workers = max(1, floor((RAM - 8 GiB reserve) / 11.2 GiB per solve))
threads per solve = cores / workers
```

| machine | workers × threads |
|---|---|
| the owner's 48 GiB, 12-core Mac | **3 × 4** |
| a 16 GiB laptop | 1 × 12 (same as before) |
| an 8 GiB machine | 1, with a warning that it will swap |
| RAM can't be read | 1 |

Before starting, `work` prints its decision as one line:

```
concurrency: 3 workers x 4 threads (RAM 48.0 GiB - reserve 8.0 GiB) / 11.2 GiB per solve; 12 cores
```

Each solve now also records, beside its output file, the thread count it ran
with, its **peak memory** and how long it took. The 11.2 GiB figure was never
re-measured (PROFILING.md §6), and these records are how it finally will be.

Files:

| file | what |
|---|---|
| `resources.py` | reads RAM and cores; `plan_concurrency` makes the decision above |
| `solver.py` | hands each solve its thread count; records peak memory |
| `worker.py` | writes threads, peak memory and solve time into each output's meta file |
| `cli.py` | `work --workers auto` (the new default) and the knobs below |
| `benchmark.py` | the throughput benchmark (§5) |
| `solver/benches/queue-equivalence.sh` | the correctness check (§4) |

Nothing in `solver/src` changed, and the solver was not forked or copied in.

---

## 2. Why this approach

1. **The solver already runs in parallel, but not efficiently at the top
   end.** Inside a single solve it splits the work across cores. Going from 1
   to 4 threads is close to a perfect 4× speedup. At 12 threads it gets about
   8×, so roughly a third of the extra cores are wasted (PROFILING.md §4).
   Several solves with 4 threads each should keep the cores busier than one
   solve with 12.
2. **Memory is the real limit.** A full-range solve needs about 11 GiB, so
   the number of solves at once has to come from RAM, not from cores. The
   8 GiB reserve leaves room for macOS and everything else. Without it, the
   48 GiB Mac would try 4 solves (44.8 GiB) and start swapping. Swapping
   would turn a speedup into a slowdown.
3. **The queue already has the hard parts.** It hands out jobs, notices a
   crashed worker, retries, checks each output file, and counts completion
   from valid files only. Running more workers reuses all of that. A second
   scheduler inside the solver would have to rebuild it.
4. **Thread count goes in an environment variable, not a solver flag.** The
   solver's thread pool already reads `RAYON_NUM_THREADS` when it starts, so
   setting it for each solve gives full control without touching the solver.
5. **Output doesn't depend on thread count.** The solver produces
   byte-identical results at 1 thread and at 12 (PROFILING.md §4). So the
   thread count is recorded in the meta file but kept out of the job's
   identity. A finished flop stays finished whatever thread count solved it.

**What we expect** (a hypothesis to measure, not a promise): more flops per
hour on the Mac. **Each individual flop gets slower** (about 2× its
12-thread time, because it has a third of the threads). The batch should
still finish sooner. Two things work against it:

- **Stragglers:** near the end of a batch, the last solve can run alone while
  cores sit idle.
- **Efficiency cores:** a worker whose threads land on the Mac's 4 slower
  cores falls behind.

---

## 3. Alternatives considered

| alternative | why not |
|---|---|
| A parallel batch driver inside `solver/src` | It would duplicate the queue's crash safety. It would also change `solver_version`, which makes every finished output count as "not done". |
| A `--threads` flag on the solver | Same problem: it means editing `solver/src`, which changes every job's identity. The environment variable does the same job with no solver change. |
| Putting the thread count in the job | Output doesn't depend on it, so this would only cause pointless re-solves (a 2×6 run would redo what a 1×12 run already stored). |
| A fixed worker count, e.g. always 3 | A 16 GiB machine would run out of memory and swap. Deriving the count from RAM makes the same command safe everywhere. |
| Only adding machines (the old #3 rule) | Still valid, and it combines with this: every machine runs its own RAM-capped number of workers against the same queue. |
| Making a single solve faster by copying `postflop-solver` into the repo | Out of scope. It brings AGPL code into the repo, and the solver is already near its ceiling inside one solve. |
| `xargs -P` over `run-subgames.sh` | That script isn't safe when several copies write to one output folder, and it has none of the queue's retry or validation. |

---

## 4. How to tell it's correct

```sh
./solver/benches/queue-equivalence.sh                    # 2 workers x 6 threads
WORKERS=3 THREADS=4 ./solver/benches/queue-equivalence.sh
WORKERS=4 THREADS=3 ./solver/benches/queue-equivalence.sh
```

This solves four flops of the small benchmark fixture twice:

1. with the solver alone, the old way;
2. through the queue, with several solves at once.

Every output must be **byte-identical** between the two runs, with no
tolerance. One flop is also compared with the committed baseline. If any
byte differs, state is leaking between solves and the check fails. It takes
1–3 minutes and needs Docker, or a `JOBQUEUE_DSN`. Machine load doesn't
affect the result.

It passed at 2 × 6 when this was built: all four flops were byte-identical,
and the result matched the baseline bit for bit. The 3 × 4 and 4 × 3 runs
happen in the measurement window (§5).

---

## 5. How it is measured

```sh
python -m infra.jobqueue.benchmark --dry-run --allow-battery   # see the plan; solves nothing
caffeinate -i python -m infra.jobqueue.benchmark                # workload A, ~15-25 min
caffeinate -i python -m infra.jobqueue.benchmark --production   # workload B, ~1-1.5 h
```

- **Workload A:** the small fixture × 8 flops. Arms are 1×12, 2×6, 3×4 and
  4×3, with 3 repetitions in rotated order, so slow drift doesn't always hit
  the same arm.
- **Workload B:** one real production subgame × 4 flops, at 1×12, 2×6 and
  3×4. This is also the first real measurement of peak memory per
  production solve.

The harness:

- refuses to run on battery;
- keeps the Mac awake for the whole run;
- waits for the machine to be quiet before each arm, and marks an arm
  **CONTAMINATED** instead of averaging it if the machine never settles;
- samples load and swap while each arm runs;
- reports flops/hour and makespan (start of the first solve to end of the
  last) for each arm, along with each flop's time and peak memory.

Results go to `solver/benches/results/` as JSON. **Numbers are quoted only
from committed result files**, in PROFILING.md §8.

As of this PR, **no throughput numbers exist yet.** The measurement needs a
quiet window (AC power, no other batches running), which the orchestrator
schedules. If production peak memory turns out higher than 11.2 GiB, or the
3-worker arm swaps, raise the default `--reserve-gb` or `--solve-gb` in a
follow-up, so the 48 GiB Mac's default becomes 2 workers.

---

## 6. Knobs

Precedence for each knob: command-line flag first, then the environment
variable, then the detected or default value. Sizes are in GiB (2^30 bytes).

| flag | env | default | what it's for |
|---|---|---|---|
| `--workers auto\|N` | — | `auto` | `auto` = as many as RAM allows. A number above that is an **error** (exit 2, nothing starts), not a warning. |
| `--threads-per-worker N` | `JOBQUEUE_THREADS_PER_WORKER` | cores ÷ workers | solver threads per solve (`RAYON_NUM_THREADS`) |
| `--solve-gb G` | `JOBQUEUE_SOLVE_GB` | 11.2 | peak memory of one solve. Lower it for small test subgames (the fixture is ~0.4). |
| `--reserve-gb G` | `JOBQUEUE_RESERVE_GB` | 8 | memory left for everything else |
| — | `JOBQUEUE_RAM_BYTES` | detected | override detected RAM (bytes) |
| — | `JOBQUEUE_CORES` | detected | override detected cores |

How RAM is detected:

- **macOS:** `sysctl hw.memsize`.
- **Linux:** the smallest of the machine's total memory and any cgroup
  memory limit. Inside a container or Kubernetes pod, the "total memory"
  figure still shows the whole host's RAM, but the pod is killed once it
  goes over its own limit. That's why the limit is read as well. Limits are
  read along the process's own cgroup path, so a limit set on a systemd
  slice on a bare Linux host counts too.

How cores are detected: the CPU set this process is allowed to use, otherwise
the machine's CPU count.
