# M10E blind-battle loop: convergence and accuracy report

Issue #9. **Outcome: NOT CONVERGED after 6 passes, so no pack candidate was
emitted, and the work is shelved (owner decision, 2027-01-02).** Passes 5 and
6 used a better average and came close; see "Passes 5-6" below. The sections
after it describe passes 2-4 as they were reported at the time.
`solver/pack/bvb-sb-bb/` deliberately does not exist.
This report gives the measurements per pass, the standard errors, the
reasons, and what it would take to finish.

Plain-English background and the decisions: `M10E-EXPLAINER.md` (same folder).
Raw outputs: `solver/out-m10e/` (git-ignored, local only): one `metrics.json`
per pass, plus `run.log`.

## The stopping rule (fixed before any pass ran)

From `bvb.ts` `CONVERGENCE`, pinned in `bvb.test.ts`. A pass K converges iff
**all** of these hold:

1. EV stability (`accuracy.ts stability`, stratified SE) for the
   **single-raised pot** (`l1-sb-bb-p50-s975`): median |ΔEV| since pass K-1
   is below **0.1×** the median class SE.
2. The same for the **3-bet pot** (`l2-sb-bb-p150-s925`).
3. **Solved-plan NashConv < 0.05bb** per blind battle. The ranges pass K was
   solved *with*, priced on the EVs that solve *produced*, give away less
   than 0.05bb in total (SB + BB) to best responses.

Budget: at most passes 2-4 (`MAX_PASS=4`).

## Passes 5-6: linear averaging (2027-01-02)

**The change.** Passes 2-4 averaged every response equally, which left pass
1's response (to 100% vs 100% EVs) a third of pass 4's plan. From pass 5 the
plan is rebuilt from the stored responses with weights 0, 1, 2, 3, ...: pass
1's is dropped and later ones count more (`averageResponses` in `bvb.ts`).
The stopping rule was not changed. The owner approved two passes with a hard
stop, and to shelve it on a miss.

| | pass 4 | pass 5 | pass 6 | bar |
|---|---|---|---|---|
| Solved-plan NashConv (bb) ± jackknife SE | 0.141 ± 0.011 | 0.066 ± 0.011 | **0.053 ± 0.014** ✗ | < 0.05 |
| p50 stability ratio (×SE) | 0.036 | 0.229 | **0.155** ✗ | < 0.1 |
| p150 stability ratio (×SE) | 0.265 | 0.267 | **0.185** ✗ | < 0.1 |
| Conservation gap, SB+BB value (bb) | 0.144 | 0.140 | 0.103 | → 0 |
| Max plan change vs response (% of hands) | 31.5 | 29.4 | 33.3 | supporting |
| Solve time | 2.33h | 2.04h | 2.05h | |

**What it says.**
- NashConv more than halved in one pass. Pass 6 misses by 0.003bb, which is
  well inside its own error, so it is a near miss and not a clear failure on
  that test. It is still a miss.
- Both stability tests clearly fail. p50, which had settled under equal
  weights, moved again: partly the one-off jump to the new plan at pass 5,
  partly because linear weights damp less.
- The responses themselves are not settling (about a third of hands still
  change between the plan and its response), so only averaging shrinks the
  movement.
- **The no-compute estimate was optimistic.** Pricing the pass-5 plan on
  pass-4 EVs predicted 0.026bb; the real solve gave 0.066bb. Use that
  estimate to rank averaging schemes, not to predict a result.

**If this is ever resumed.** Pass 7's plan and ranges are prepared in
`solver/out-m10e/pass-7/`; raise `MAX_PASS` on the command at the end of this
file (about 2h a pass, wall power needed). How many passes it would take is
not known. More flops would shrink the larger error, the 3-bet pot's class SE.

## Results per pass (passes 2-4)

Pass 1 is the existing M8.7F solve (`solver/ev-strat/`, 100% vs 100% ranges).
Each later pass re-solves both subgames on the same 25 stratified flops with
the damped plan from the previous pass (fictitious play: the new response
counts 1/k).

| | pass 2 | pass 3 | pass 4 | bar |
|---|---|---|---|---|
| p50 stability: median ΔEV (bb) | 0.681 | 0.390 | **0.018** | |
| p50 stability ratio (×SE) | 1.505 | 0.810 | **0.036** ✓ | < 0.1 |
| p150 stability: median ΔEV (bb) | 1.469 | 0.534 | **0.319** | |
| p150 stability ratio (×SE) | 1.257 | 0.431 | **0.265** ✗ | < 0.1 |
| Solved-plan NashConv (bb) ± jackknife SE | 0.440 ± 0.027 | 0.202 ± 0.014 | **0.141 ± 0.011** ✗ | < 0.05 |
| … of which SB / BB (bb) | 0.268 / 0.172 | 0.080 / 0.121 | 0.070 / 0.071 | |
| Conservation gap, SB+BB value (bb)¹ | 0.296 | 0.242 | 0.144 | → 0 |
| Max plan change vs response (% of hands)² | 70.8 | 35.2 | 31.5 | supporting |
| Inner CFR+ NashConv (bb) | 4e-6 | 3e-6 | 4e-7 | (solver accuracy) |
| Postflop exploitability, median % pot (p50 / p150) | 0.28 / 0.29 | 0.29 / 0.28 | 0.29 / 0.28 | |

¹ The subtree is zero-sum, so SB's and BB's values sum to zero once the EVs
match the ranges being played. Pass 1 (100% ranges) read 0.796bb.
² A supporting statistic only. Classes near indifference move forever at no cost.

**What the trend says.** The single-raised pot has settled. The 3-bet pot and
the overall self-consistency are improving at a steadily slowing rate:
NashConv × k = 0.88, 0.61, 0.56. That is roughly a 1/k decay, which is what
fictitious play gives. A rough extrapolation puts NashConv below 0.05bb
around **pass 11-15** and the 3-bet stability ratio below 0.1 around **pass
8-10**. That is about 7-11 more passes of ~2.1h each (**~15-23h of
compute**). It is an extrapolation from three points, not a promise.

**Why it is slow (diagnosed, not guessed).** On fixed EVs, each class's value
in the flatted pot and in the 3-bet pot is a fixed number, so the inner
equilibrium is almost pure per class. Pass to pass, whole groups flip:
at pass 4 BB's AQo, KQo, AJo, KJo and A9o moved from 3-betting to flatting,
while T9o, 95o and Q9o moved the other way. SB's jam/call split swaps the
same way (QQ, 88, JTo, ATo). Only the 1/k averaging damps these swings,
hence the 1/k convergence. This is the BB linear-versus-polar 3-bet choice,
and it is exactly where the 3-bet pot's EVs are coarsest.

## Standard errors (carried through, owner decision 3)

Pass 4, `accuracy.ts --flop-set solver/flops/set-25.json` (stratified
estimator):

| Subgame | Composition | Median class SE | p90 | Max |
|---|---|---|---|---|
| p50 single-raised pot | 0.000 PASS | 0.486bb | 0.791bb | 1.591bb |
| p150 3-bet pot | 0.000 PASS | **1.207bb** | 1.957bb | 3.816bb |

For comparison, pass 1 (100% ranges, docs/16): 0.438bb and 1.350bb.

- **The NashConv SE (±0.011bb at pass 4)** is a leave-one-flop-out
  jackknife over the 25 boards. It ignores stratification, which usually
  makes it conservative. 0.141bb is about 13 SEs above zero and 8 SEs above
  the 0.05bb bar, so "not converged" is not a noise artifact.
- **The stability ratio** compares the movement against the class SE. The
  3-bet pot's large SE makes its 0.1× bar *easier* to reach in bb terms
  (0.12bb), and it still fails at 0.32bb.
- A grader using these EVs would subtract the SE (`verdictForEvLoss`), and
  in the 3-bet pot that is over a big blind per class. Owner decision 3
  accepted that coarseness. It is not the reason this stopped.

## Compute

Summed from the solver's own per-solve timings (the machine's wall clock
jumped during the run, so log timestamps are not a reliable duration):

| Pass | p50 (25 flops) | p150 (25 flops) | Total |
|---|---|---|---|
| 2 | 84.3 min | 29.7 min | 1.90h |
| 3 | 81.1 min | 35.0 min | 1.94h |
| 4 | 102.2 min | 37.8 min | 2.33h |
| **Total** | | | **6.17h** |

Add about 2 minutes for one pass-4 solve that was killed and redone (see the
note below), plus about 15 seconds of CFR per step. That is slightly over the
3-6h approved. The overrun is pass 4, which took 2.33h against the
~1.9h/pass estimate used when deciding to run it. The launch waited about
55 minutes for the coach engine (`build/engine serve`) to exit. It exited on
its own, so nothing was forced past the 90-minute cap.

**A process note, for the record.** The loop was briefly stopped after pass 3
on a wrong budget estimate (based on the jumping wall clock). It was then
resumed once the per-solve seconds showed pass 4 fit. Steps are deterministic
(verified: the pass-4 plan regenerated byte-identical, and the pass-3 metrics
reproduced exactly), and finished flops are skipped, so the interruption
changed no number.

## Limitations (all still apply to any future candidate)

- **Scope:** folded to SB only. No limps; 2.5bb open; 7.5bb 3-bet; the 4-bet
  is all-in only.
- **Class-level independence:** cross-player card removal is ignored (cfr.ts).
- **Postflop abstraction:** one bet size per street; rake zero; 25 flops.
- **All-in equity** comes from a 2,000-sample Monte Carlo table (about 1 point
  per class matchup). That error is not in any SE.
- **The 2% floor:** every class sits in every postflop solve at at least 2%
  weight so that it keeps an EV. That slightly distorts the solved ranges.
- **The NashConv SE is a jackknife, not stratified;** see above.

## How to continue

Shelved. To resume, pass 7 is prepared; only missing flops are solved:

    MAX_PASS=8 nohup caffeinate -i ./solver/preflop/run-m10e.sh >> solver/out-m10e/run.log 2>&1 & disown

The stopping rule is unchanged. If it fires, build the candidate with
`npx tsx solver/preflop/bvbPack.ts --pass K`. The builder refuses any pass
whose `metrics.json` is not converged, and it runs the composition gate and
the pack validator before writing.
