# Coach eval run v2-candidate (2026-12-25)

## Run metadata

| field | value |
|---|---|
| git_sha | 28852e3 |
| prompt_version | coach-prompt:v2-draft3 |
| model | smollm2-1.7b-instruct-q8 |
| engine_threads | 8 |
| engine_max_batch | 8 |
| hardware | Apple M4 Pro, CPU only |
| quiet_window | True |
| reps | 3 |
| run_id | 8a2469c6 |
| eval_set_sha256 | da9dee3f4ba48f9e |
| cases | 30 |
| load_before | 3.55 |
| started_utc | 2026-12-25T19:58:13Z |
| engine_restart_per_pass | True |
| load_after | 11.98 |

## Summary

| metric | live | review | all |
|---|---|---|---|
| calls | 90 | 90 | 180 |
| engine-called | 90 | 90 | 180 |
| grounded on first try | 100.0% | 96.7% | 98.3% |
| grounded after retry | 100.0% | 96.7% | 98.3% |
| template fallback | 0.0% | 3.3% | 1.7% |
| 503 unavailable | 0 | 0 | 0 |
| uncached template (retry out of time) | 0 | 0 | 0 |
| finish_reason=length | 6 | 0 | 6 |
| client p50 (s) | 1.17 | 1.43 | 1.31 |
| client p95 (s) | 1.46 | 1.90 | 1.78 |
| server p50 (s) | 1.17 | 1.43 | 1.31 |
| server p95 (s) | 1.46 | 1.90 | 1.78 |
| mean prompt tokens | 414.70 | 419.70 | 417.20 |
| mean cached tokens | 251.40 | 252.60 | 252.00 |
| mean generated tokens | 32.20 | 50.40 | 41.30 |

**By street**

| street | calls | first try | after retry | template | 503 |
|---|---|---|---|---|---|
| flop | 48 | 100.0% | 100.0% | 0.0% | 0 |
| preflop | 36 | 91.7% | 91.7% | 8.3% | 0 |
| river | 48 | 100.0% | 100.0% | 0.0% | 0 |
| turn | 48 | 100.0% | 100.0% | 0.0% | 0 |

**By verdict**

| verdict | calls | first try | after retry | template | 503 |
|---|---|---|---|---|---|
| acceptable | 18 | 100.0% | 100.0% | 0.0% | 0 |
| blunder | 48 | 93.8% | 93.8% | 6.2% | 0 |
| correct | 72 | 100.0% | 100.0% | 0.0% | 0 |
| inaccuracy | 42 | 100.0% | 100.0% | 0.0% | 0 |

**By split**

| split | calls | first try | after retry | template | 503 |
|---|---|---|---|---|---|
| holdout | 72 | 95.8% | 95.8% | 4.2% | 0 |
| tune | 108 | 100.0% | 100.0% | 0.0% | 0 |

Determinism: 0 of 60 (case, mode) pairs gave different texts across reps.

## Cache-hit pass

60 of 60 calls served from cache; client p50 0.00 s, p95 0.00 s.

## Invented-reasoning flags

0 of 59 texts flagged (none).

## Samples

#### preflop-01 (tune)

preflop, board (preflop), BTN, Q6s, no bet to face; chose **Raise to 2.5bb** (best), verdict **correct**

- live [llm]: You raised to 2.5bb, which is the solver's best option.
- review [llm]: You raised to 2.5bb, which is the solver's best option. The verdict is correct. The reason is that raising to 2.5bb is the best action given the solver's margin of error and the position. The option marked best is raising to 2.5bb.

#### preflop-02 (tune)

preflop, board (preflop), BB, 65o, facing a bet; chose **Call** (best), verdict **correct**

- live [llm]: You called the flop, which is the solver's best option.
- review [llm]: You called the flop, which is the solver's best option. The verdict is correct, as calling is the solver's best option. The option marked best is calling.

#### preflop-03 (tune)

preflop, board (preflop), BB, 74s, facing a bet; chose **Fold** (not best), verdict **correct**

- live [llm]: You folded, which is the correct action, as it costs 0.13bb against the best option and inside the solver's margin of error.
- review [llm]: You folded in the preflop stage of the big blind position with the hand 74s. The verdict is correct, as it costs 0.13bb against the best option, inside the solver's margin of error (0.24bb), and it is the best option. The best option is to call.

#### preflop-04 (tune)

preflop, board (preflop), BTN, 97s, no bet to face; chose **Fold** (not best), verdict **inaccuracy**

- live [llm]: You folded, which is an inaccuracy, as it costs 1.13bb against the best option, even after the solver's margin of error (0.46bb).
- review [llm]: You folded in the preflop 97s hand, which is an inaccuracy. The verdict is that you made an incorrect decision. The reason is that it costs 1.13bb against the best option, even after the solver's margin of error (0.46bb). The best option is to raise to 2.5bb.

#### preflop-05 (holdout)

preflop, board (preflop), BTN, QJo, no bet to face; chose **Fold** (not best), verdict **blunder**

- live [llm]: You folded QJo preflop from the button, which is a blunder, as it costs 1.27bb against the best option.
- review [llm]: You folded QJo preflop from the button position, resulting in a blunder. The verdict is that you made a mistake, as the best option is to raise to 2.5bb. The reason from the Why line is that it costs 1.27bb against the best option, even after the solver's margin of error (0.35bb).

#### preflop-06 (holdout)

preflop, board (preflop), BB, A7o, facing a bet; chose **Fold** (not best), verdict **blunder**

- live [llm]: You chose to fold, which is a blunder. The verdict is that you made a mistake by folding, as it costs 1.19bb against the best option, even after the solver's margin of error.
- review [template]: Fold costs 1.19bb against the best option, even after the solver's margin of error of 0.43bb, so it is graded a blunder. The solver's best option was Call.

#### flop-01 (holdout)

flop, board 9h 8s 7d, BB, high_card, facing a bet; chose **Fold** (not best), verdict **blunder**

- live [llm]: You folded, which is a blunder. The verdict is Blunder, and the reason is that it costs 2.15bb against the best option.
- review [llm]: You folded, which is a blunder. The verdict is Blunder. The reason is that it costs 2.15bb against the best option. The best option is to call, as it is the only option that doesn't lose money.

#### flop-02 (holdout)

flop, board 6s 5d 4h, BTN, high_card, facing a bet; chose **Raise to 4.5bb** (best), verdict **correct**

- live [llm]: You raised to 4.5bb, which is one of the solver's best options. The verdict is correct.
- review [llm]: You raised to 4.5bb, which is one of the solver's best options. The verdict is correct. The solver frequency for calling is 98%, making it the best option.

#### flop-03 (tune)

flop, board 8s 7h 5d, BB, high_card, no bet to face; chose **Check** (best), verdict **correct**

- live [llm]: You checked the flop, which is one of the solver's best options, and the verdict is correct.
- review [llm]: You checked the flop, which is one of the solver's best options. The verdict is correct, as checking is a good decision in this situation. The best option is to check, as it aligns with the solver's recommendation.

#### flop-04 (tune)

flop, board 8s 7h 5d, BB, high_card, no bet to face; chose **Bet to 1.8bb** (best), verdict **correct**

- live [llm]: You bet to 1.8bb, which the solver deemed one of the best options.
- review [llm]: You bet to 1.8bb, which is one of the solver's best options. The verdict is correct. The solver's best option is to bet to 1.8bb, making it the option marked best.

#### flop-05 (holdout)

flop, board 8s 7h 5d, BTN, high_card, no bet to face; chose **Check** (best), verdict **correct**

- live [llm]: You checked the flop, which is one of the solver's best options, and the verdict is correct.
- review [llm]: You checked the flop, which is one of the solver's best options. The verdict is correct, as checking is a solid play in this situation. The best option is to check, as it aligns with the solver's recommendation.

#### flop-06 (tune)

flop, board 9d 6c 2s, BTN, high_card, no bet to face; chose **Check** (not best), verdict **correct**

- live [llm]: You checked the flop, which is correct according to the solver, as it costs only 0.05bb against the best option and is small enough to count as correct.
- review [llm]: You checked the flop, which is correct as it costs only 0.05bb against the best option and is small enough to count as correct. The verdict is that you did the right thing, as the best option is to bet to 1.8bb, which is the option marked best.

#### flop-07 (tune)

flop, board 7d 6h 2c, BTN, high_card, facing a bet; chose **Call** (not best), verdict **inaccuracy**

- live [llm]: You chose to call, but the solver's verdict is that this action is inaccurate because it costs 0.2bb against the best option.
- review [llm]: You called the flop, but the verdict is an inaccuracy. The best option is to fold, as it costs 0.2bb against the best option.

#### flop-08 (tune)

flop, board 7d 6h 2c, BB, high_card, facing a bet; chose **Raise to 4.5bb** (not best), verdict **inaccuracy**

- live [llm]: You raised to 4.5bb, but the verdict is inaccurate because it costs 0.35bb against the best option, making it a bad call.
- review [llm]: You raised to 4.5bb, but the verdict is an inaccuracy. The best option is to fold, as it costs 0.35bb against the best option.

#### turn-01 (tune)

turn, board 6s 5d 4h 5c, BTN, two_pair, facing a bet; chose **Call** (not best), verdict **acceptable**

- live [llm]: You called the turn bet, which is an acceptable decision according to the solver, as it costs 0.15bb against the best option.
- review [llm]: You called the turn bet, which is the solver's most frequent action in this situation, costing 6.65bb. The verdict is Acceptable, as the solver also plays this 62.7% of the time. The best option is to call, as it costs 0.15bb against the best option.

#### turn-02 (tune)

turn, board 9d 6c 2s Ah, BB, high_card, no bet to face; chose **Check** (not best), verdict **acceptable**

- live [llm]: You checked the turn, which is an acceptable play according to the solver, as it costs 0.15bb against the best option and is played 59.6% of the time.
- review [llm]: You checked the turn, which is an acceptable play, as the solver plays this 22% of the time and it costs 0.15bb against the best option. The solver's best option is to bet to 3.6bb, which is the option marked best.

#### turn-03 (holdout)

turn, board 6s 5d 4h Ts, BB, high_card, facing a bet; chose **Call** (not best), verdict **blunder**

- live [llm]: You called the turn bet, which is a blunder as it costs 1.5bb against the best option.
- review [llm]: You called the turn, which is a blunder. The verdict is Blunder, and the reason is that it costs 1.5bb against the best option. The best option is to fold, as it costs 1.5bb.

#### turn-04 (tune)

turn, board 9d 6c 2s 7c, BB, straight, facing a bet; chose **Fold** (not best), verdict **blunder**

- live [llm]: You chose to fold, which is a blunder. The verdict is that you made a mistake by folding, as it costs 12.75bb against the best option.
- review [llm]: You folded, which is a blunder. The verdict is Blunder. The reason is that it costs 12.75bb against the best option. The best option is to call, as it costs 0.05bb.

#### turn-05 (holdout)

turn, board 6s 5d 4h 2s, BB, high_card, no bet to face; chose **Check** (best), verdict **correct**

- live [llm]: You checked the turn, and the verdict is correct. The solver's best option is to check, as it's one of the options with a high equity of 45.5%.
- review [llm]: You checked the turn, which is one of the solver's best options. The verdict is correct, as checking is a good decision in this situation. The best option is to check, as it aligns with the solver's recommendation.

#### turn-06 (tune)

turn, board 6s 5d 4h Ad, BTN, one_pair, no bet to face; chose **Check** (best), verdict **correct**

- live [llm]: You checked the board, which is the solver's best option according to the verdict.
- review [llm]: You checked the board, which is the solver's best option, according to the verdict. The equity of Check is 67.1%, making it the solver's recommended play. The option marked best is Check.

#### turn-07 (tune)

turn, board 7d 6h 2c 7h, BB, three_of_a_kind, no bet to face; chose **Check** (best), verdict **correct**

- live [llm]: You checked the turn, which is one of the solver's best options, and the reason is that it's a good equity choice.
- review [llm]: You checked the turn, which is one of the solver's best options. The verdict is correct, and the best option is to check.

#### turn-08 (holdout)

turn, board 7d 6h 2c Qc, BTN, one_pair, no bet to face; chose **Check** (not best), verdict **inaccuracy**

- live [llm]: You checked the turn, but the solver says it's an inaccuracy because it costs 0.15bb against the best option.
- review [llm]: You checked the turn, which is an inaccuracy as it costs 0.15bb against the best option. The best option is to bet to 6bb, as it is the solver frequency 100% and the best choice.

#### river-01 (holdout)

river, board 7d 6h 2c 8d 2d, BB, two_pair, facing a bet; chose **Fold** (not best), verdict **acceptable**

- live [llm]: You chose to fold, which is an acceptable decision according to the solver. The solver recommends calling 20.8% of the time, and it costs 0.15bb against the best option.
- review [llm]: You folded, which is an acceptable decision. The solver plays this 20.8% of the time, and it costs 0.15bb against the best option. The best option is to call, as it costs 0.15bb and is the solver's most frequently played action.

#### river-02 (tune)

river, board 7d 6h 2c Jh 6d, BB, two_pair, facing a bet; chose **Fold** (not best), verdict **blunder**

- live [llm]: You chose to fold, which is a blunder. The verdict is Blunder, and the reason is that it costs 0.95bb against the best option.
- review [llm]: You folded, which is a blunder. The verdict is Blunder, the reason is because it costs 0.95bb against the best option, and the best option is to call.

#### river-03 (holdout)

river, board 8h 8c 3s Tc 3h, BB, two_pair, no bet to face; chose **Bet to 13.9bb** (not best), verdict **blunder**

- live [llm]: You checked the board, but the verdict is a blunder. The reason is that it costs 1.45bb against the best option, which is to bet to 13.9bb.
- review [llm]: You checked the board, but the verdict is a blunder. The reason is that it costs 1.45bb against the best option, and the best option is to bet to 13.9bb.

#### river-04 (tune)

river, board 9h 8s 7d Ks Kc, BB, two_pair, no bet to face; chose **Bet to 9.6bb** (not best), verdict **blunder**

- live [llm]: You checked the board, but the verdict is a blunder. The reason is that it costs 1.85bb against the best option, which is to bet to 9.6bb.
- review [llm]: You checked the board, but the solver found it to be a blunder. The best option is to bet to 9.6bb, as it costs 1.85bb against the best option.

#### river-05 (holdout)

river, board 7d 6h 2c 3d Kd, BTN, high_card, no bet to face; chose **Bet to 3.6bb** (not best), verdict **correct**

- live [llm]: You checked the board, and the verdict is correct. The reason is that it costs only 0.1bb against the best option, small enough to count as correct.
- review [llm]: You bet to 3.6bb, which is correct according to the solver, as it costs only 0.1bb against the best option and is a small enough bet to count as correct. The best option is to check, as it is the only option that doesn't cost any money to face.

#### river-06 (holdout)

river, board 8s 7h 5d 6c Kh, BB, one_pair, no bet to face; chose **Bet to 6bb** (not best), verdict **inaccuracy**

- live [llm]: You bet to 6bb, but the verdict is inaccurate because it costs 0.45bb against the best option, which is to check.
- review [llm]: You checked the board, but the solver's best option was to bet to 6bb, which costs 0.45bb against the best option.

#### river-07 (tune)

river, board 8s 7h 5d 2c 5c, BB, one_pair, no bet to face; chose **Bet to 13.9bb** (not best), verdict **inaccuracy**

- live [llm]: You bet to 13.9bb, but the verdict is inaccurate because it costs 0.45bb against the best option.
- review [llm]: You checked the board, but the solver found your bet to be inaccurate. The best option is to bet to 13.9bb, as it costs 0.45bb against the best option.

#### river-08 (tune)

river, board 9d 6c 2s Td Tc, BTN, three_of_a_kind, facing a bet; chose **Raise to 21bb** (not best), verdict **inaccuracy**

- live [llm]: You raised to 21bb, but the verdict is an inaccuracy because it costs 0.45bb against the best option, and the best option is to call.
- review [llm]: You raised to 21bb, but the verdict is inaccurate. The best option is to call, as it costs 0.45bb against the best option, making it the most profitable call.
