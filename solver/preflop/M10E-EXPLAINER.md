# M10E: the blind-battle preflop solve, in plain English

Issue #9. This explains what was built, why it was built this way, what else
was considered, and what the numbers can and cannot be trusted for. The
numbers themselves are in `M10E-CONVERGENCE.md` (same folder).

**Headline: the loop did not converge, so no pack candidate was produced, and
the work is shelved (2027-01-02).** Nothing on the site depends on it.

**What happened last.** The first four passes averaged every answer equally,
including the first one, which assumed both players hold every possible hand.
Two more passes gave later answers more weight and dropped the first. That cut
what a perfect opponent could gain from 0.141bb to 0.053bb per hand, just over
the 0.05bb bar. But the hand values were still moving between passes in both
pots, at 1.5 to 2 times the allowed amount. The alternatives were to loosen the
bar after seeing the result, which would make it meaningless, or to keep buying
passes without knowing how many it needs. Sections below describe the first
four passes unless they say otherwise.

Who built what: the postflop solving engine is
[b-inary/postflop-solver](https://github.com/b-inary/postflop-solver)
(AGPL-3.0), run offline. Everything else here (the preflop solver, the loop,
the pack builder and these documents) was built by AI agents.

---

## The question

When everyone folds to the small blind, what should the small blind do with
each hand, and how should the big blind respond? And for every choice, how
much is it worth in big blinds?

## The one-paragraph answer to "how"

A preflop decision is only worth what the hand is worth *after* the flop, so
the preflop solve sits on top of postflop solves. We already had postflop
solves for the two pots a blind battle can reach (the raised pot and the
3-bet pot, 25 flops each). But those were solved as if each player held
*every* hand, which nobody does. So we ran a loop: solve preflop on the
postflop values, see which hands actually reach each pot, re-solve those pots
with those hands, and repeat until the answer stops moving.

---

## Decisions, and why

### 1. Only the blind battle (owner decision 1)

Of the four postflop games solved in M8.7F, only two complete a preflop tree:
once it is folded to the small blind, every way the hand can end is either a
fold, the raised pot (`l1-sb-bb-p50-s975`), the 3-bet pot
(`l2-sb-bb-p150-s925`), or an all-in before the flop (decided by equity, no
postflop play). The other two solved games (`p60`, `p65`) would need 3-bet
pots that were never solved, so using them would mean inventing values.

### 2. The tree is the same pruned tree as everywhere else

From `tree.ts`: the small blind cannot limp; it folds or raises to 2.5bb. The
big blind folds, calls, or 3-bets to 7.5bb. The small blind then folds,
calls, or goes all-in. The big blind folds or calls the all-in. One size per
decision. This is the existing project-wide model, not something new.

### 3. A real game solver (CFR) inside each pass, not a threshold

The earlier BTN-vs-BB slice had no 3-bet, so with fixed postflop values the
big blind's decision was a simple threshold. Here the big blind's 3-bets and
the small blind's responses depend on each other, so there is a genuine
two-player game to solve inside every pass. `cfr.ts` gained an option to
solve just this two-player corner of the six-player tree. Two players is
what makes it possible to measure how far from perfect a strategy is
(NashConv, below), which the six-player tree does not allow.

**CFR+ rather than plain CFR.** The first version used plain CFR. Its
averaged strategy left a few near-indifferent all-in decisions wobbling: for
example the big blind called a jam with 55 only 40% of the time when calling
was 0.19bb better. Those hands are so rare at that point in the tree that the
overall error measure barely noticed. CFR+ (a standard, faster variant) fixed
it: the worst gap between a played action and the best action fell to about
0.001bb. The switch was made before any re-solve compute started, and pass
1's step was re-run with it, so every pass used the same solver.

### 4. Damping, done on "realization plans"

If each pass simply replaced the ranges with the newest answer, the two
players can chase each other forever (the BTN slice saw this in its second
iteration). The standard fix is fictitious play: average the new answer into
the running answer, with the new one counting 1/k at pass k.

What gets averaged matters. We average the probability that each hand
reaches each point of the tree ("realization plans"). An average of those is
always a valid strategy, and the ranges each postflop game needs are read
directly off them. Averaging the per-decision percentages instead would not
be a valid average.

### 5. The 2% floor goes into the solver's input only

Every hand is kept in each postflop solve at at least 2% weight, so every
hand keeps a value and the loop can still tell if a folded hand should come
back (the BTN slice's "coverage leak" lesson). The floor is applied only to
the range files handed to the postflop solver. The strategy being averaged
is never padded, so the damping averages what was actually played.

### 6. The stopping rule was fixed before any pass ran

Both of these, on both pots:

1. **The values stopped moving.** The median change in hand values between
   two passes is below 0.1x their own sampling error (`accuracy.ts
   stability`). This is the project's standing rule since docs/14's
   2026-08-07 correction: past that point another pass chases a change ten
   times smaller than the noise.
2. **What was solved is self-consistent.** The ranges a pass was solved
   *with*, priced on the values that same solve *produced*, give away less
   than 0.05bb per blind battle to a perfect counter-strategy (NashConv
   below 0.05bb, half of the 0.10bb "correct" band). This catches what rule 1
   cannot: averaging shrinks movement by construction, but it cannot fake
   self-consistency.

A budget was also fixed: at most three re-solve passes (passes 2-4, about 2
hours each), inside the 3-6 hours the owner approved. If the rule had not
fired by then, the plan was to stop and say so rather than publish.

### 7. Standard errors travel with every number (owner decision 3)

Each action's value comes with its flop-sampling standard error, computed
with the same stratified formula used for every other class value (the
formula was moved out of `evtable.ts` into a shared function, unchanged, so
there is one copy). Folding is exact and carries no error. The all-in's value
comes from the equity table, whose own Monte Carlo error is not included.

### 8. A candidate, not a release (owner decision 4), and only if converged

`bvbPack.ts` writes `solver/pack/bvb-sb-bb/preflop.json` with
`"status": "candidate"`, and only for a pass whose stopping rule fired.
Before writing, it also runs the composition gate and a validator: legal
classes and flops, frequencies summing exactly, exact fold values, and no
meaningfully played action clearly worse than the best. Nothing would read
the file: no catalog row, no `/play` wiring, no publish, no change to
`srp-btn-bb`. **No pass converged, so the file was not written.**

---

## Alternatives considered

| Alternative | Why not |
|---|---|
| Use the pass-1 values directly (no loop) | They price every hand against an opponent holding every hand. docs/14 showed this makes ranges far too wide. |
| Include the p60/p65 games | Their 3-bet pots were never solved; a tree using them would invent values or drop 3-bets. |
| Best-response threshold like `rangeUpdate.ts` | Correct only without a 3-bet. Here the two players' 3-bet and response frequencies interact. |
| Plain CFR | Left rare all-in decisions visibly wrong in the published frequencies (decision 3). |
| Damp per-decision percentages | Not a valid average of strategies; realization plans are. |
| More flops instead of more passes | Would shrink the error bars (the binding error), but it is a different and larger compute decision. Noted as the improvement path. |
| A fixed number of passes | The project already learned this lesson (docs/14): stop on a measured rule. |

---

## Honest caveats

**1. It did not converge, and that is the main result.** After three
re-solve passes (6.2 hours of solving), the single-raised pot's values had
settled (0.036x their noise, well under the 0.1x bar). The 3-bet pot's values
were still moving (0.27x), and the strategy the last pass was solved with
still gave away 0.14 +/- 0.01bb per blind battle to a perfect
counter-strategy, against a 0.05bb bar. Both were improving every pass, but
more slowly each time.

**2. Why it is slow.** With the postflop values held fixed, each hand's best
play is almost always all-or-nothing. So between passes whole groups of
hands flip: the big blind's offsuit broadways (AQo, KQo, AJo, KJo) jumped
from 3-betting to flatting at pass 4, while weak offsuit hands jumped the
other way. Only the averaging calms that down, and averaging converges at
roughly 1/(pass number). A rough extrapolation says 7-11 more passes (~15-23
hours). That is a guess from three data points.

**3. The pass-4 numbers would be tempting to ship anyway. They should not
be.** They would pass the composition gate and the validator, but by the
measured self-consistency they are still about three times the "correct"
grading band away from an equilibrium of their own values. A strategy
graded against them could be marked wrong for something the converged
answer would call right.

**4. Coarse 3-bet-pot values.** Even when converged, the 3-bet pot's class
values carry a median standard error of 1.2bb (single-raised pot: 0.49bb)
at 25 flops. The owner accepted that coarseness. It means grading inside the
3-bet pot would be very forgiving until more flops are solved.

**5. Model limits that never go away:** no limps, one size per decision,
4-bet all-in only, rake zero, cross-player card removal ignored at the
class level, all-in equity from a sampled table (about 1 point per matchup),
and a 2% floor keeping every hand in each postflop solve.

**6. A process slip, recorded.** The loop was briefly stopped after pass 3
because the machine's clock jumped and made the compute look over budget.
Once the solver's own timings showed pass 4 fit, it was resumed. Every step
is deterministic and was checked to reproduce byte-for-byte, so no number
changed. Pass 4 then ran longer than estimated, so total solving was 6.17
hours, slightly over the approved 3-6.

## Status

Shelved by the owner's rule: two more passes, then stop if it still missed.
The code and tests stay in the repo, and the solved data stays local and
git-ignored. `M10E-CONVERGENCE.md` has the command to resume.
