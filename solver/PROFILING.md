# Solver profiling — issue #4

Scaffolding for issue #4: a fixed benchmark input, a criterion bench, an
end-to-end timing harness, an equivalence check against a committed baseline,
a profiling script, the baseline numbers, and review hints for the
parallelisation work.

**Provenance.** The solving engine is `b-inary/postflop-solver` (AGPL-3.0),
used unmodified as a git dependency. Everything else here, including the
`solver/src` glue, the job queue, this parallelism, the benchmarks and these
documents, was written by AI coding agents and reviewed through CI. None of it
was hand-written by the repo owner. The parallelism for #4 lives in the #3
job-queue workers (`infra/jobqueue/`), not in `solver/src/**`; it is described
in [`infra/jobqueue/PARALLELISM.md`](../infra/jobqueue/PARALLELISM.md).
Nothing in this document changes solver behaviour.

---

## 1. Where the hot path actually lives (read this first)

**The heavy compute is not in `solver/src/`. It lives in the dependency
`postflop-solver`** (git dependency `b-inary/postflop-solver` @ `9d1509f`,
AGPL-3.0, pinned in `Cargo.lock`). `solver/src/` is about 610 lines of glue:

| file | what it does | share of runtime |
|---|---|---|
| `src/lib.rs` | builds the one betting tree (`build_game`) | build + allocate ≈ 40 ms, < 1% (§4d) |
| `src/bin/root-ev.rs` | `solve()`, then reads root EVs and writes JSON | the `solve()` call is ~all of it |
| `src/main.rs` | `solve()`, then walks N scripted /play instances | instance walk **< 1 s** for 200 instances (measured: "200 instances in 0s") |

Both binaries call `postflop_solver::solve(&mut game, 1000, 0.003 * pot, false)`.
That runs Discounted CFR (DCFR) until exploitability reaches 0.3% of the pot,
checked every 10 iterations. Everything expensive happens inside it:

- `solver::solve_recursive`: the DCFR tree walk. It does regret matching,
  cumulative regret/strategy updates, and the i16/u16 compressed-storage
  encode/decode, because `allocate_memory(true)` turns compression on.
- `game::evaluation::evaluate_internal`: terminal payoffs (fold and showdown,
  using an inclusion–exclusion card-removal pass). This is the leaf cost.
- `utility::compute_exploitability`, which calls `compute_best_cfv_recursive`:
  a best-response pass run every 10 iterations.

**It is already multithreaded.** The `rayon` feature is enabled in
`Cargo.toml` (`features = ["rayon"]`). With it on, `utility::for_each_child`
is `node.action_indices().into_par_iter().for_each(op)`. Every node's children
(chance nodes have about 45–48 turn/river cards, player nodes have 2–4
actions) become a rayon fork–join, nested all the way down the tree. The
best-response pass uses the same helper. The thread count is rayon's global
pool default, which is **one worker per logical CPU (12 on the M4 Pro below)**.
`RAYON_NUM_THREADS` overrides it.

Measured on the benchmark input (§4): **1→2→4 threads gives 2.03× and 3.96×**,
which is near-linear, and the medium input reached 8.1× at 12 threads. The
output is **bitwise identical at 1 and 12 threads**. Each child writes its own
row of `cfv_actions`, and the cross-child reductions run serially after the
join, in a fixed order and in f64. So rayon's scheduling order never reaches
the arithmetic.

### So what can "parallelise the hot path" mean here?

| level | what it is | reachable without forking the dependency? | expected gain | cost / risk |
|---|---|---|---|---|
| **A. Inside one solve** (fork–join over tree children) | Already done by `postflop-solver` + rayon | — it is the status quo | 8× of a possible ~9–10× on 12 mixed P/E cores; little headroom left | Improving it means changing `solve_recursive`/`evaluate_internal`, i.e. **vendoring or forking** the AGPL crate into the repo. That is out of `solver/src/**` scope unless the fork lives there. |
| **B. Across flops** (N `root-ev` processes, or N solves on a thread pool in one process, each with `RAYON_NUM_THREADS = cores/N`) | The batch scripts run flops **sequentially** on purpose | **Yes**: run several `root-ev` solves at once from the #3 job-queue workers (`infra/jobqueue/`), each child given `RAYON_NUM_THREADS`; no `solver/src` change | Recovers the sub-linear tail of A, because coarse-grained work has no fork–join overhead and no tiny late subtrees. Worth measuring: 2×6 or 3×4 threads against 1×12 | **Memory.** `run-subgames.sh` records ~11.2 GB peak per 100%-range solve, so 2 concurrent solves fit in 48 GB and 4 do not. Measure `--input production` RSS before choosing N. Determinism is free: flops are independent. |
| **C. Across subgames** | Same as B, one level up (4 subgames × 25 flops in `run-m87f.sh`) | **Yes** | Same as B; B and C share the pool | Same memory ceiling. Also keep "completion is a count" honest when the work is interleaved. |
| **D. Across /play instances** (`main.rs` walk loop) | Real, in-crate, and serial today | **Yes**, in `src/main.rs` (not pursued) | **≈0**: the walk is < 1 s against a 10–300 s solve | Needs a `PostFlopGame` per thread (`play`/`apply_history` mutate it) and a **per-instance RNG seed**. Without one, the single xorshift stream is consumed in a different order and every instance changes. The equivalence check would catch that, correctly. |
| **E. Tune A without changing it** | `RAYON_NUM_THREADS` (macOS has no user-level core pinning, so "P-cores only" just means 8 threads), `custom-alloc` (nightly only; targets the 10% allocator share in §5) | Yes (env / features) | Small, but measurable: try 8 (P-cores only) against 12 | Not really "writing a parallelisation". Treat it as a control, not the deliverable. |

**Recommendation (decided on #4, 2026-12-25):** do **B (with C on top)**,
and do it in the #3 job-queue workers rather than in `solver/src/**`. It is
the only level that is (a) not already done and (b) able to move the batch's
wall-clock. The queue already has leases, retries, output validation and
completion counting, so running several solves at once belongs there, not in
a second scheduler inside the solver. Its design question is
`workers × threads-per-worker` under a memory ceiling: the worker count is
capped from detected RAM, and each solve gets its thread count through
`RAYON_NUM_THREADS` in the child's environment. Leaving `solver/src` alone
also keeps `solver_version`, and with it every job's idempotency key,
unchanged. Level A would mean vendoring the AGPL `postflop-solver` crate
into the repo, which is out of scope.

---

## 2. The fixed benchmark input

`benches/fixtures/bench-3bp.json` on flop **`Qc9c4d`**:

- **Geometry:** the real `l2-sb-bb-p150-s925` subgame (pot 15bb, stack
  92.5bb), built through `potluck_solver::build_game`. That is the same tree
  code every production binary uses.
- **Ranges:** narrowed to 129 OOP and 195 IP combos so that a converged solve
  is ~10 s at 12 threads and ~75 s at 1 thread. Production subgames use 100%
  ranges (1176 × 1176 combos) and take 30–347 s per flop at 12 threads
  (`ev-strat/*/*.run.log`, n = 100: median 125 s, mean 137 s).
- **Memory:** 0.8 GB raw / 0.4 GB compressed, about 0.42 GB peak RSS.

Do not edit the fixture. The baseline in `benches/baseline/` was produced from
it. If the input changes, the equivalence check is comparing against nothing.

`--input production` in `bench.mjs` runs `subgames-m87f/l1-sb-bb-p50-s975.json`
on the same flop. That is the subgame carrying 72% of postflop traffic, at
100% ranges. Use it for the final speedup claim. It was **not measured** for
this baseline (see §6).

---

## 3. How to reproduce

All commands run from the repo root unless noted. On a laptop, **always wrap
timing runs in `caffeinate -i`**. Close other heavy work first, too: see §6
for what happens otherwise.

```sh
# Build (unchanged binaries)
cd solver && cargo build --release && cd ..

# 1. Criterion micro-benchmarks (library path, fixed 10 DCFR iterations)
cd solver
caffeinate -i cargo bench --bench solve                       # default pool (12)
RAYON_NUM_THREADS=1 caffeinate -i cargo bench --bench solve   # single thread
cd ..
#   bench-3bp/build_allocate        tree + memory allocation
#   bench-3bp/dcfr_iterations/10    10 × solve_step, no exploitability checks
#   bench-3bp/exploitability        one best-response pass
#   HTML report: solver/target/criterion/report/index.html

# 2. End-to-end wall clock of the real root-ev binary, to convergence
caffeinate -i node solver/benches/bench.mjs --runs 5 --threads 1,2,4,8,12
caffeinate -i node solver/benches/bench.mjs --input production --runs 2 --threads 12

# 3. Equivalence against the committed baseline (BOTH binaries)
./solver/benches/equivalence.sh
RAYON_NUM_THREADS=1 ./solver/benches/equivalence.sh

# 4. Profile (no sudo): macOS `sample` + inferno flamegraph (+ samply if installed)
cargo install inferno samply           # once, user-level
RAYON_NUM_THREADS=1 ./solver/benches/profile.sh
./solver/benches/profile.sh            # all threads: shows the parallel slack
```

`cargo flamegraph` needs dtrace, and on macOS that means `sudo`. It is not
used. `profile.sh` builds a separate `target/profiling` binary with line-table
debug info, so the release binaries the batch uses are untouched.

### Equivalence: what "the same output" means

`equivalence.sh` runs **both** unmodified binaries on the fixture:

- `root-ev` produces per-hand root EVs, weights and exploitability.
- `potluck-solver` produces 50 scripted /play instances (seed 1).

It compares them with `benches/compare.mjs` against
`benches/baseline/bench-3bp.Qc9c4d.{ev.json,instances.json.gz}` (SHA-256 in
`benches/baseline/SHA256SUMS`, 16 KB total). Output is either
`BITWISE IDENTICAL`, `within tolerance: max |dEV| …`, or `FAIL …` with the
first offending hand.

| quantity | tolerance | why |
|---|---|---|
| root EV per hand | 0.05 chips = 0.005bb | 1/10 of the pack's 0.05bb EV-loss quantisation step (`EV_STEP_BB`), and ~80× below the ~0.4bb cross-flop SE in docs/16 |
| range weight | 1e-6 | independent of the solve. A mismatch means the *input* changed |
| exploitability | 0.05 chips | value at the stopping iteration |
| hand order, flop, pot, stack | exact | |
| instances: u8 freq / EV-loss / equity | ±1 step | |
| instances: dealt hands, sampled bot actions, runout cards | exact | a moved probability that flips one RNG sample rewrites the rest of the script, and that is reported as FAIL |

The comparator was checked against a perturbed baseline: +0.001 chips passes
"within tolerance", and +0.2 chips fails on the right hand.

**Verified 2026-12-20:** `equivalence.sh` printed `BITWISE IDENTICAL` for
both binaries at the default 12 threads and at `RAYON_NUM_THREADS=1`.

**Today the code is bitwise identical across thread counts.** A level-B/C
parallelisation, with independent flops, should stay **bitwise identical**. If
it doesn't, something shared is leaking between solves. Tolerance is only
there for changes that legitimately reorder float sums.

`--update` rewrites the baseline. It is for a deliberate change to solver
behaviour, never for a speedup.

---

## 4. Baseline numbers

**Machine:** Apple M4 Pro, 12 cores (8 performance + 4 efficiency;
`hw.perflevel0/1.physicalcpu`), 48 GB RAM, macOS 15 (Darwin 24.6.0).
**Toolchain:** rustc 1.97.1 (Homebrew), cargo 1.97.1, release profile with
`lto = true`. Thread count is set via `RAYON_NUM_THREADS`.

### 4a. End-to-end `root-ev` to convergence, fixture input (5 runs per row)

`node solver/benches/bench.mjs --runs 5 --threads 1,2,4,8,12`, 2026-12-20.
That includes process start, build, allocate, solve to 0.3% pot, and JSON
export.

| threads | runs (s) | mean (s) | stddev (s) | CV | speedup vs 1t | efficiency |
|---:|---|---:|---:|---:|---:|---:|
| 1 | 76.14, 79.54, 74.49, 74.08, 74.11 | 75.67 | 2.32 | 3.1% | 1.00× | 100% |
| 2 | 37.33, 37.30, 37.45, 37.37, 37.39 | 37.37 | 0.06 | 0.2% | 2.03× | 101% |
| 4 | 19.00, 19.16, 19.07, 19.14, 19.08 | 19.09 | 0.06 | 0.3% | 3.96× | 99% |
| 8 | 11.91 (1 clean run, see §6) | — | — | — | ~6.4× | ~79% |
| 12 | 9.86; 9 s and 10 s solve-time lines from two `equivalence.sh` runs | ~10 | — | — | ~7.6× | ~63% |

The 1–4 rows are clean, with the machine otherwise idle. The 8 and 12 rows are
**indicative, not measured to the same standard**. The 8-thread sweep was hit
by laptop sleep and by heavy load from other jobs: 607 s and 1124 s outliers,
load average 75–120. Re-run them with `caffeinate -i` on a quiet machine
before quoting them.

### 4b. A wider input, one run each (determinism check)

Wider ranges (258 OOP × 320 IP combos), pot 55, stack 975, `Qc9c4d`
(scratch config, not committed):

| threads | wall | user CPU | peak RSS |
|---:|---:|---:|---:|
| 12 | 48.3 s | 439.5 s | 1.77 GB |
| 1 | 391.3 s | 364.1 s | 1.76 GB |

That is **8.1× at 12 threads**, and the `.ev.json` output was byte-identical
(`cmp`). User CPU at 12 threads is 21% higher than at 1 thread. That gap is
the cost of fork–join and stealing, plus slower E-cores taking work. The 1t
wall exceeding its user time shows that run also had some contention.

### 4c. Production-shaped runtimes (from the completed M8.7F batch, default threads)

From `ev-strat/*/*.run.log` (100 flops, 4 subgames, 100% ranges): solve time
min 30 s, **median 125 s**, mean 137 s, max 347 s per flop. Run sequentially,
that is the ~4 h batch.

### 4d. Criterion (`cargo bench --bench solve`), CONTAMINATED run

These were run on 2026-12-20 with the machine's 1-minute load average between
40 and 84 on 12 cores, from other jobs. They prove that the bench works. They
are **not** a baseline. Re-run on a quiet machine.

| bench | 12 threads (default) | 1 thread | ratio |
|---|---:|---:|---:|
| `build_allocate` | 40.5 ms [36.2, 45.1] | 40.1 ms [35.7, 43.9] | 1.0× (serial, as expected) |
| `dcfr_iterations/10` | 1.53 s [1.23, 1.84] | 5.61 s [4.65, 7.03] | 3.7× (vs 8× on a quiet machine, §4b) |
| `exploitability` | 138 ms [115, 165] | 496 ms [427, 578] | 3.6× |

Even under load, the build is ~40 ms against seconds of solve, and one
exploitability pass costs about the same as one DCFR iteration (0.5 s against
5.6 s/10 at 1 thread). `solve()` runs that pass every 10 iterations, which
matches the ~10% `compute_best_cfv_recursive` share in the profile (§5).

Criterion compares each run against the **previous run in
`target/criterion`**, whatever its thread count. The `change:` lines from back-
to-back 12t/1t runs are meaningless. Use named baselines instead:

```sh
cargo bench --bench solve -- --save-baseline before        # on main
cargo bench --bench solve -- --baseline before             # on your branch
```

---

## 5. Profile findings

`RAYON_NUM_THREADS=1 ./solver/benches/profile.sh` was run on 2026-12-20. It
used macOS `sample` at 1 ms intervals over one full converged solve of the
fixture: 262,454 samples across 2 threads. The main thread is parked waiting on
the one rayon worker, so 130,597 samples are busy and those are the
denominator. A samply recording of the same run also succeeded
(`benches/profiles/root-ev.1t.samply.json.gz`; it is not committed and can be
regenerated). The machine was heavily loaded during this run: the solve took
177 s against 75 s clean. Sampling records the process's own stacks, so the
*proportions* below hold, while the absolute time does not.

Flamegraph: **`benches/profiles/root-ev.1t.svg`**. It shows busy samples only,
with rayon fork–join frames removed from between recursion levels so that the
solver's own frames line up.

| self % | total % | function (crate `postflop_solver`) | what it is |
|---:|---:|---|---|
| **66.1** | 66.6 | `game::evaluation::PostFlopGame::evaluate_internal` | terminal payoff at every fold/showdown leaf: the card-removal inclusion–exclusion sweep over both ranges. **The hot spot.** |
| 13.8 | 89.8 | `solver::solve_recursive` | the DCFR walk itself: regret/strategy update, i16/u16 compressed encode/decode (inlined) |
| 5.1 | 9.6 | `solver::regret_matching_compressed` | current strategy from compressed regrets, at every decision node |
| 2.5 | 2.5 | `sliceop::sum_slices_uninit` | summing children's counterfactual values |
| 1.0 | 1.0 | `utility::slice_absolute_max` | scale factor for i16 regret compression |
| — | 9.8 | `utility::compute_best_cfv_recursive` | the best-response pass behind the every-10-iterations exploitability check |
| **10.5** (sum) | — | `libsystem_malloc` + `memset` | per-node `Vec` allocations for `cfv_actions` / `cfreach` / the f64 accumulator |

Reproduce the table with
`node solver/benches/hotspots.mjs solver/benches/profiles/root-ev.1t.sample.txt`.

**Reading it:**

- **~90% of busy time is the DCFR iteration, and ~10% is the exploitability
  check.** Build and allocate are not visible at this scale. `src/` code does
  not appear at all.
- **Leaf evaluation dominates (2/3).** Every fold/showdown terminal, under
  every turn × river runout, runs an O(hands) sweep. Fork–join (level A)
  spreads exactly this work, and it is why level A already scales well: the
  leaves are numerous, independent and roughly equal in size.
- **The allocator is 10% of single-thread time.** On 12 threads that share
  grows, because `malloc` contends across threads. That is the most likely
  part of the 8×-not-12× gap besides the E-cores. The dependency's
  `custom-alloc` feature exists to remove it, but it needs nightly. Use it as
  a control experiment, not as the deliverable.
- **Notes on the tools.** `inferno-collapse-sample` kept only 21,924 of
  ~262k samples on these deep recursive stacks, so a flamegraph built from it
  is badly wrong. `hotspots.mjs --folded` rebuilds the collapsed stacks from
  the `sample` call graph instead (130,620 busy samples, which matches). Not
  yet captured: a **12-thread profile**, which is where idle/parked share,
  fork–join overhead and allocator contention would show. Run
  `./solver/benches/profile.sh` on a quiet machine.

---

## 6. What could not be measured (and why)

- **8- and 12-thread rows at the 5-run standard, clean criterion numbers,
  a 12-thread profile, and `--input production`.** During the baseline session the laptop was on
  battery and slept mid-run, and other jobs pushed the 1-minute load average
  to 75–120 on 12 cores. A 12 s solve took 607 s and 1124 s. Those runs were
  discarded, not averaged. A second attempt at the 8/12-thread rows later
  that evening started at load 76–84 and gave 708 s and 135 s for a ~12 s
  solve. It was stopped. `bench.mjs` now prints the load average per run and
  warns when it exceeds the core count.
- **Production memory per process** (`--input production` peak RSS). Level B
  depends on this number. The ~11.2 GB figure comes from comments in
  `run-subgames.sh` and was not re-measured here.
- **P-core-only scaling** (`RAYON_NUM_THREADS=8` against 12 on a quiet
  machine).

---

## 7. Review hints for the parallelisation PR

> **Where level B landed (2026-12-25):** in the #3 job-queue workers, not in
> `solver/src`. `work --workers auto` runs RAM-capped workers, each solve with
> `RAYON_NUM_THREADS = cores / workers`. Measured in §8, that was *slower*
> than one 12-thread solve on workload A, so the default is now 1 worker; see
> [`infra/jobqueue/PARALLELISM.md`](../infra/jobqueue/PARALLELISM.md).
> Correctness: `benches/queue-equivalence.sh` (byte-identical to solo solves).
> Throughput: `python -m infra.jobqueue.benchmark` (workload A, and B with
> `--production`), reported in §8 from committed `benches/results/` files
> only. The in-process hints below (per-instance RNG, nested pools, output
> ordering) apply only if a driver inside `solver/src` is ever built; the
> queue runs one process per solve, so none of them arise there.

**What to measure (report all of it in this file):**

1. **Speedup against cores, with variance.** Use `bench.mjs` with
   `--threads 1,2,4,8,12 --runs 5` before and after, on the same quiet machine
   under `caffeinate -i`. Report mean ± stddev and the raw runs. A difference
   smaller than about 2 stddev is not a result.
2. **The Amdahl fraction.** Fit `T(n) = T1·(s + (1−s)/n)` to the sweep. The
   1–4 thread data above implies a serial fraction near zero at those counts.
   The fall-off at 8–12 threads is closer to **P/E core asymmetry and
   fork–join overhead** than to serial code: 8 P-cores plus 4 E-cores is about
   9.5 "P-equivalents", so 8× at 12 threads is already near the hardware
   ceiling for level A. For level B, report the effective throughput as
   **flops per hour on the 100-flop batch**, not seconds per flop.
3. **Throughput vs latency.** Level B makes a single flop *slower*, because
   each solve gets fewer threads, and the batch *faster*. Measure both, and
   say which one the issue cares about (the batch).
4. **Memory per worker.** Use peak RSS from `bench.mjs` (`/usr/bin/time -l`)
   at production size × concurrent solves. That must stay under physical RAM
   minus headroom, because swap turns a 2× win into a 0.5× loss
   (`run-subgames.sh` already says this about two concurrent solves on 16 GB).
5. **Equivalence.** `equivalence.sh` at 1 thread and at default threads. Level
   B should keep **BITWISE IDENTICAL**.

**Determinism pitfalls:**

- **Float reduction order.** Float addition is not associative. Today's code
  is deterministic because child results land in fixed slots and are summed
  serially afterwards. A `par_iter().sum()`, an atomic float add
  (`atomic_float.rs` exists in the dependency), or a shared accumulator would
  make results depend on scheduling. Then run-to-run differences appear, the
  10-iteration convergence check can trip one block earlier or later, and EVs
  move by far more than 1 ulp.
- **RNG streams.** `main.rs` draws instances from one sequential xorshift
  stream. Parallel instances need a per-instance seed, derived from (seed,
  flop, k). Otherwise the output changes even when every solve is identical.
  That is a new baseline, so call it out explicitly.
- **Output ordering.** Results collected from worker threads must be written
  in the input order (flop list order, hand order), or comparisons break.
- **Nested rayon pools.** Solving several games inside one process on the
  global pool lets them share 12 workers: fine for throughput, misleading for
  per-solve timing. If you build a `ThreadPool` per solve, `install()` the
  solve in it. `RAYON_NUM_THREADS` only configures the *global* pool.

**Memory per thread (level A):** each nested `solve_recursive` frame allocates
`num_actions × num_hands` f32 for `cfv_actions`, plus `num_hands` f64 at
chance nodes. That is small (a few KB to about 100 KB). It is allocated per
node visit, though, so with 12 threads the system allocator is on the hot
path: look for `malloc`/`free` frames in the profile. The `custom-alloc`
feature (a stack allocator, nightly only) exists to remove them. The big
arrays (strategy, regrets, ~11 GB at production size) are shared by every
thread and are not duplicated per thread. **Per process (level B) they are
duplicated**, which is the binding constraint.

**Scope reminders:** don't change the betting tree (`lib.rs`) or the
convergence target. Either one changes the game being solved, and the
equivalence check will (correctly) fail. Don't touch the pack format or the
published pack.

---

## 8. Cross-flop parallelism results (2026-12-25)

**Short version: on this machine and workload, running several solves at
once was slower than one solve with all 12 threads.** Two solves at once
added about 6% to the batch time, three added 8%, four added 12%. So `work`
now defaults to **1 worker using every core**. `--workers auto` is still
there as the RAM-derived *maximum*, for workloads where it might help.

Source: [`benches/results/queue-20261225T073546Z.json`](benches/results/queue-20261225T073546Z.json),
the unmodified file the benchmark wrote. Every number below comes from it.
To re-print the table:
`python -m infra.jobqueue.benchmark --summarize solver/benches/results/queue-20261225T073546Z.json`.

### 8a. Method

- **Workload A:** the `bench-3bp` fixture × the 8 flops in
  `fixtures/queue-bench-flops.txt`, through the real queue (local Postgres in
  Docker, real worker processes, real `root-ev`). `--solve-gb 1`.
- **Arms** (workers × `RAYON_NUM_THREADS`, 12 cores): 1×12, 2×6, 3×4, 4×3.
  3 repetitions, with the arm order rotated each repetition.
- **Machine:** Mac16,8 (M4 Pro, 8 performance + 4 efficiency cores, 48 GiB),
  macOS 15.6.1, on AC power, `caffeinate -i` for the whole run. Binary
  sha256 `042d6211…e0`, `solver@0ad59ffcfa7b3870`, repo at `34597f7`.
- **Makespan** = wall time from starting `work` to the queue draining. All 12
  runs exited 0 with 8/8 flops solved.

### 8b. Results

| arm | makespan, 3 runs (s) | **median makespan** | flops/hour (median) | vs 1×12 | peak RSS/solve | swapouts |
|---|---|---:|---:|---:|---:|---:|
| **1×12** | 96.5, 94.1, *264.5* | **96.5 s** | **298.4** | — | 0.63 GiB | 0 |
| 2×6 | 101.3, 102.3, *204.9* | 102.3 s | 281.5 | 6.0% slower | 0.63 GiB | 0 |
| 3×4 | 104.6, 104.2, 104.2 | 104.2 s | 276.3 | 8.0% slower | 0.63 GiB | 0 |
| 4×3 | 106.7, 109.1, 108.4 | 108.4 s | 265.8 | 12.3% slower | 0.63 GiB | 0 |

*Italics* = outlier (§8c). The medians are over all 3 runs, which ignores a
single outlier without having to pick it out by hand. Dropping the two
outliers and averaging the other runs gives the same ranking: 1×12 95.3 s,
2×6 101.8 s, 3×4 104.3 s, 4×3 108.1 s. Outside the outliers the spread
within an arm is 0.4–2.5 s, much smaller than the 6–13 s gaps between arms,
so the ranking is a real result and not noise.

### 8c. Caveat: every arm was marked CONTAMINATED

Before each arm, the harness waits up to 15 minutes for the 1-minute load
average to fall below 2.0. It never did. This Mac idles at a load of about
3–5 (the Docker VM, the IDE and desktop apps). So all 12 runs carry the
CONTAMINATED flag (load at the start of the arm: 2.7–5.0). The summary table
the harness printed at the time showed "-" for every arm, because it only
averaged clean runs.

Why the comparison still holds: every arm ran under the same background
load, interleaved over the same hours in rotated order. The background load
slows all arms. It doesn't favour one. The absolute times would be somewhat
lower on a truly idle machine. The *ordering* is what this section relies on.

**The two outliers:** 1×12 in repetition 3 (264.5 s) and 2×6 in repetition 3
(204.9 s). These were the last two runs. While they ran, the load average
was 115 and 93 on average (peaks 183 and 145), against 11–20 for every other
run. In other words, something else heavy was running on the machine. The
log doesn't record what. The wall-clock gap before the last run (about
6.5 hours, for a wait capped at 15 minutes) also shows the Mac slept in
between. `caffeinate -i` stops idle sleep, not a closed lid or a manual
sleep. Both outliers are shown in the table. The medians and the
outliers-dropped means are robust to them, and the ranking doesn't change
either way.

Fixes in this PR so a future run on this Mac can be clean: `--max-load`
(§8g), and the summary now always prints an all-runs median beside the
clean-only mean ± sd.

### 8d. Why concurrency lost here

The per-flop solve times in the results file split the loss into two parts:

1. **Concurrent solves gave back most of their per-thread efficiency gain.**
   Run alone, the solver uses its threads more efficiently at 4 threads than
   at 12 (§4a: 99% against about 63%). If that held under concurrency, three
   4-thread solves would need about a third less total CPU time than one
   12-thread solve. They didn't. Total solve-seconds × threads per batch:

   | arm | CPU-seconds per batch (median) | vs 1×12 |
   |---|---:|---:|
   | 1×12 | ~1140 | — |
   | 2×6 | 1088 | −4.6% |
   | 3×4 | 1092 | −4.2% |
   | 4×3 | 1061 | −6.9% |

   Only 4–7% was saved. Solves running side by side slow each other down.
   They share the memory system and caches, and some threads land on the 4
   efficiency cores. This run doesn't separate those causes. It only shows
   their combined effect.
2. **The tail.** Eight flops of uneven size, split across 2–4 workers, don't
   finish together. The last solves run while other workers sit idle, and an
   idle worker can't hand its cores to a running solve. Makespan minus
   (total solve time ÷ workers) is 0.3 s for 1×12, about 11 s for 2×6, 13 s
   for 3×4 and 20 s for 4×3.

The tail (11–20 s) is bigger than the CPU saved (roughly 4–7 s of makespan),
so every concurrent arm lost.

**What this does not settle.** On a long batch (the 100-flop production
run), the tail is paid once and spread over many more flops. The small CPU
saving could then add up to a small win, at most around 5%. That is a
hypothesis. Nobody has measured it. Workload B (`--production`: a real 100%
range subgame at about 11 GiB per solve) hasn't been run either. It would
also test whether bigger trees, whose solves scale less well across 12
threads, change the answer. Until one of those runs says otherwise, the
measured answer is 1 × all cores.

### 8e. Equivalence (correctness)

`queue-equivalence.sh` was run at `WORKERS=3 THREADS=4` and at
`WORKERS=4 THREADS=3`. Both times, all 4 flops (Qc9c4d, AcQcTd, AcQd5h,
Ac9c8d) came out **BYTE-IDENTICAL** to solo solves. Qc9c4d was **BITWISE
IDENTICAL** to the committed baseline (129 + 195 hands), and the script
printed `queue-equivalence: OK`. Along with the 2×6 pass when the harness
was built, every arm benchmarked here gives exactly the same output. Thread
count and concurrency change speed only, never results.

The first attempt at those two runs exited 2 before solving anything. The
system `python3` has no `psycopg`, and the script needs a Python that does.
Running it with `PYTHON=.venv/bin/python` fixed that. The script's error
message now says this.

### 8f. Recommendation (what changed)

- **`work` defaults to 1 worker, `RAYON_NUM_THREADS` = all cores.** That is
  the fastest arm measured. It is also the safest with production-size
  solves (about 11 GiB each): one solve can't push the machine into swap,
  while three at once would use about 34 GiB of 48.
- **`--workers auto` stays, as the RAM-derived maximum**
  (`floor((RAM − reserve) / per-solve size)`). Use it only on a workload where
  concurrency has been measured to help, for example if larger trees stop
  scaling inside one solve. `--workers N` still errors above that maximum.
- **More machines still add throughput linearly.** Each machine runs its own
  1×all-cores worker against the same queue. That is the #3 scaling rule,
  and nothing here changes it.
- Peak RSS for the fixture was 0.63 GiB per solve, with 0 swapouts in every
  arm. The production per-solve figure (11.2 GiB, §6) is still unverified,
  pending workload B.

### 8g. Running it again cleanly on this Mac

```sh
caffeinate -i .venv/bin/python -m infra.jobqueue.benchmark --max-load 6
```

`--max-load` (alias of the old `--load-threshold`; default **2.0**) sets the
load average to wait for before each arm. The default stays an **absolute
2.0** rather than "relative to the load at start". A baseline taken at the
start would quietly accept whatever was already running, such as another
batch, and call it clean. Raising it is an explicit choice, recorded in the
results file's `gates.load_threshold`. On this Mac, 6 is about 1–3 above
idle and still catches a second heavy job, like the load of 93–183 that hit
the outliers. Keep the lid open: `caffeinate -i` doesn't stop lid-close
sleep.
