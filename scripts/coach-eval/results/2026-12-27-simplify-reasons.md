# Can the local engine simplify a correct reason? (2026-12-27)

**Result: no, not reliably. No "Explain it simpler" button was shipped.**

`lib/play/reason.ts` now works out why a decision was good or bad. This test asked
SmolLM2-1.7B-Instruct q8 to rewrite 40 of those reasons (28 mistakes, 12 good
decisions, sampled from the published pack) for a beginner. It was given fixed
definitions, "big blinds" spelled out, two worked examples and temperature 0.
About 1.3 s per reply.

- 8 of 40 failed automatic checks: 6 called a mistake "a good choice", 2 invented a number.
- At least three of the 32 that passed were wrong when read: a pair of sixes was
  given "a strong kicker", a win rate was swapped with the price, and one said
  betting makes more when the reason said checking does.
- Most of the rest repeated the source almost word for word, so nothing was simplified.

An earlier run (5 spots, 3 seeds, no examples) also defined "top pair" wrongly and
gave the player's hand to the opponent.

One run, one prompt, one reader. A larger model could do better; the gate to repeat is
the same: pass the checks, then hold up when read.
