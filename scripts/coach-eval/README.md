# Coach eval (#61, epic #52 C8)

Measures the coach: how often its texts are grounded, how often it falls back
to the template, how fast it is, and whether grounded texts are actually any
good (invented-reasoning flags plus a blind rubric). It runs the real engine
on this Mac (CPU only) against the **local** Supabase stack. It never touches
`.env.local`, production or a deploy.

**Latest result:** `results/2026-12-25-prompt-v4.md` (#83). Prompt v3 stays;
the v4 draft did not ship. On the new `fresh83` split v4 grounded better (100%
after retry vs 96.7%, no templates) and swapped nothing, but a blind rubric
scored it lower: 85% faithful, 87% free of invented reasons, 88% clear, against
v3's 95%, 93% and 88%. It more often put the player's own cost on the best
option ("the best option was Fold, as it costs 0.95bb"). What #83 does ship: a
grounding check that rejects a cost put on the wrong option (on v3 it caught 3
of 180 first tries, none shown), wider swap and verdict counters, raw data for
every report, and the `fresh83` split. Earlier reports: #81's v3
`results/2026-12-25-prompt-v3.md`, #78's v2 `results/2026-12-25-prompt-v2.md`,
#61's v1 `results/2026-12-25.md`.

## What is here

| file | what |
|---|---|
| `eval-set.json` | the 120 committed cases: #61's 30, #78's 30-case `fresh` holdout, #81's 30-case `fresh81` and #83's 30-case `fresh83` (see below) |
| `build_eval_set.py` | builds `eval-set.json` from the #44 fixture (`--check` to verify) |
| `seed_db.py` | seeds the cases into the local DB through the real play API, as player2 |
| `serve-api.sh` | runs the API for the eval: loopback engine, no `--reload`, coach log to `.local/` |
| `run_eval.py` | the measured run, through `POST /api/coach/explain` |
| `engine_proc.py` | starts and restarts the engine binary for `run_eval.py --manage-engine` |
| `diagnose.py` | in-process tuning tool: shows rejected texts and why (not for final numbers) |
| `rubric.py` | blind rubric export/import for an independent scorer |
| `report.py` | writes run reports and the before/after report (with a sanitizer) |
| `swaps.py` | automatic action-swap count ("You checked", "your check", "Checking was a blunder" when the player bet), shown by `diagnose.py` and the before/after table |
| `verdicts.py` | automatic count of texts that never state their verdict (#83) |
| `rawdata.py` | writes and re-checks `results/raw/`: every rubric score and every wide-sample text, so the numbers can be recomputed (#83) |
| `client.py`, `cache.py`, `logparse.py`, `metrics.py`, `flags.py`, `casefacts.py`, `localonly.py` | helpers |
| `results/` | committed results: `<date>-<label>.{json,md}` and the final `<date>.md`; `results/raw/` holds the rubric scores and wide samples |
| `.local/` | git-ignored: decision ids, API logs, engine key, rubric key and scores |

Tests: `.venv/bin/python -m pytest scripts/coach-eval` and
`bash scripts/coach-eval/serve-api.test.sh`.

## The eval set

30 cases, all of which call the engine. Six are preflop: the button raises (the
best option), the big blind calls (best), a fold that is graded correct
because the loss is inside the margin of error, a fold graded as an
inaccuracy, and two fold blunders (one for each seat). The other 24 are
postflop, 8 on each street, with these verdicts: 9 correct (at least 3 of
them the best option and at least 2 not), 3 acceptable (every one the fixture
has), 6 inaccuracy and 6 blunder. They also cover both hero seats, hands
facing a bet and hands not facing one, at least 4 flops and at least 5 hand
classes. 12 cases are **holdout** and 18 are **tune**.

**Fresh holdout (#78).** Both of #61's splits have now been seen. So
`eval-set.json` also holds 30 `fresh-*` cases in split **`fresh`**:
- the same quotas, without acceptable (all 3 acceptable options the fixture has are in the #61 set): 6 preflop slots, and 8 per street with 10 correct, 7 inaccuracy and 7 blunder;
- built with seed 78 on fixture hands that neither the 30 #61 cases nor #61's 200-decision wide sample (seed 200) used.

`build_eval_set.py` writes all 60 cases, and the first 30 stay byte for byte the same. Measure on the fresh split with `run_eval.py --split fresh` (`--split 61` gives the old 30). For the rubric, use `rubric.py export --split fresh`.

**Second fresh split (#81).** By #81 the `fresh` split had been seen too. So
the set also holds 30 `fresh81-*` cases in split **`fresh81`**:
- the same quotas as `fresh`;
- built with seed 81 on fixture hands that none of the 60 earlier cases and neither earlier wide sample used (#61's seed 200 and #78's seed 78; `build_eval_set.seen_wide_samples` rebuilds both exactly as they were drawn).

The first 60 cases stay byte for byte the same (a test pins their hash). Measure with `run_eval.py --split fresh81` and `rubric.py export --split fresh81`.

**Third fresh split (#83).** By #83 the `fresh81` split and #81's seed-81
wide sample had been read too, and only 26 of the fixture's 120 hands were
still unseen, too few for 30 cases on distinct hands. So the 30 `fresh83-*`
cases in split **`fresh83`**:
- use the same quotas as `fresh`;
- are drawn with seed 83 from a pool of 120 **pack** hands (`build_eval_set.pack_hands`) that none of the 90 earlier cases and none of the three earlier wide samples (seeds 200, 78 and 81) used. Each pool hand's steps are the line a fixture hand would record: the continuing preflop action, then the most frequent action at each later hero node. The play API accepts any pack hand, so `seed_db.py` seeds them like the others.

The first 90 cases stay byte for byte the same (a test pins their hash). Measure with `run_eval.py --split fresh83` and `rubric.py export --split fresh83`. `diagnose.py --wide N` now uses `--wide-seed 83` by default and skips all 120 case hands and the three earlier samples; `--wide-seed 81`, `78` or `200` rebuilds that earlier sample exactly.

Each case stores every step up to and through the target decision. A
postflop case then continues with the most frequent action at each later
node until the hand ends. So a change to the fixture cannot move the set, and
the tests re-grade the committed file against the pack.

**Left out on purpose:** `ungraded` and `reference`-graded decisions. The play
API cannot produce them honestly: only migration 0004's legacy backfill
writes `ungraded`, and no current code writes `reference` with a real verdict.
The service also answers `ungraded` with the template and never calls the
engine, so those cases would say nothing about accuracy or latency. The
#56/#58 tests already cover that template path.

To rebuild (only if the quotas change): `python scripts/coach-eval/build_eval_set.py`.

## Runbook

Run every step from this worktree, with `PY=.venv/bin/python` (or the main
checkout's `.venv`). Never print `ENGINE_API_KEY`, passwords or tokens.

1. **Stack.** Run `npm run localdb:up`. It reuses the running stack and
   writes `.env.localdev`. Then check that migration 0017 is applied:
   `docker exec supabase_db_potluck-local psql -U postgres -Atc "select to_regclass('public.coach_explanations')"`.
2. **Engine key.** Run `(umask 077; openssl rand -hex 16 > scripts/coach-eval/.local/engine.key)`.
3. **Engine** (terminal A). The engine repo is read-only: do not build in it.
   ```sh
   KEYFILE="$PWD/scripts/coach-eval/.local/engine.key"
   cd ~/code/inference-engine
   ENGINE_API_KEY="$(cat "$KEYFILE")" ./build/engine serve models/smollm2-1.7b-instruct-q8 \
     --port 8090 --api-key-env ENGINE_API_KEY
   ```
   You should see `... (max batch 8, 8 threads, API key required)`.
4. **API** (terminal B):
   ```sh
   ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY_FILE=scripts/coach-eval/.local/engine.key \
     bash scripts/coach-eval/serve-api.sh v1
   ```
   The script refuses to start if port 8011 is busy. If another worktree's
   `dev:local` is using it, stop that worktree's server, or set
   `COACH_EVAL_API_PORT=8012` here and pass `--api http://127.0.0.1:8012` to
   `seed_db.py` and `run_eval.py`.
5. **Seed:** run `$PY scripts/coach-eval/seed_db.py`. It prints the expected
   and actual verdict for each case and stops on any mismatch. Running it
   again creates nothing new.
6. **Measure** (in the quiet window; see below). Stop the terminal-A engine
   first: `--manage-engine` starts the engine itself and restarts it before
   every pass, so no pass rides on another's prefix cache.
   ```sh
   $PY scripts/coach-eval/seed_db.py --reset
   $PY scripts/coach-eval/run_eval.py --label v1 --reps 3 --quiet-window --manage-engine
   ```
   It writes `results/<date>-v1.{json,md}`. Leave out `--quiet-window` when
   the machine is busy; the report records that flag and the load average
   before and after.
7. **Tune** (outside the window). Run `$PY scripts/coach-eval/diagnose.py --label draft1 --key-file scripts/coach-eval/.local/engine.key`
   for the tune split only. For the overfitting check, add `--wide 200`. It uses
   `--wide-seed 78` by default and skips every eval hand and #61's seed-200
   sample; `--wide-seed 200` reproduces #61's sample.
   Follow the prompt-tuning protocol in the #61 Plan comment. Edit only
   `api/coach/prompt.py`, using local draft versions `coach-prompt:v2-draftN`.
8. **Bump.** Set `PROMPT_VERSION = "coach-prompt:v2"`, re-pin the two lines
   in `api/test_coach_prompt.py`, run pytest, then **restart the API**
   (it does not reload).
9. **Measure again:** `$PY scripts/coach-eval/run_eval.py --label v2 --reps 3 --quiet-window --manage-engine`.
10. **Rubric and report:**
    ```sh
    $PY scripts/coach-eval/rubric.py export --runs v1 v2
    # an INDEPENDENT agent scores .local/rubric-blind.md -> .local/rubric-scores.json
    $PY scripts/coach-eval/rubric.py import
    $PY scripts/coach-eval/report.py --before v1 --after v2 \
      --rubric scripts/coach-eval/.local/rubric-summary.json --decision "..." --notes notes.md \
      --name 2026-12-25-prompt-vN   # without --name it writes results/<date>.md
    ```
11. **Teardown.** Press Ctrl-C in the engine and API terminals, then delete
    `.local/engine.key`. Stopping the stack is optional. **Don't** purge it,
    because other worktrees share it.

### Quiet window

The engine runs on the CPU (8 threads) and competes with everything else on
the machine. Before steps 6 and 9, stop the k3d load-test cluster, solver
batches, builds, other test runs, any other `engine serve`, and any other
worktree's `dev:local` that is writing to the local DB. This Mac idles at a load
average of about 3, so the gate is "1-minute load below 5 and falling". Every
run records the load before and after it.

One 3-rep run takes about 1 warm-up call, 180 measured calls and 60
cache-hit calls, which is roughly 5–8 minutes. Before and after together,
with a restart in between, take about 20 minutes, so ask for a 30-minute
window.

### How a run works

- Each call sends `x-request-id: ce-<run>-<case>-<mode>-<rep>`. That id joins
  the call to the API's `coach explanation` log line, which carries the
  server time, the attempts, the tokens and `finish_reason`.
- `coach grounding failed` lines are matched to calls by decision, in call
  order. Calls are strictly one at a time.
- Before each rep, the harness deletes the cached rows for the current
  prompt version. It deletes only rows that belong to player2 **and** to the
  seeded eval decisions, so anyone else's cache is left alone. If any
  first-pass reply still comes back `cached=true`, the run aborts.
- Live calls go first, in one seeded order. Review calls follow in a
  different order. One cache-hit pass at the end is reported separately.
- With `--manage-engine`, the engine restarts before each pass, followed by
  one warm-up call in that pass's mode. Review latency is then measured with
  only the shared system prompt cached. Without it, review rides on live's
  cache: about 300 of 310 prompt tokens were cached in the phase-1 smoke check.
- A 404 means the seed is gone, and the run aborts. That happened during
  development, when another worktree wiped player2's play rows. Reseed and
  run again.
- Results contain no emails, user or decision ids, tokens, home paths, or the
  local user or host name. `report.sanitize` refuses to write anything that
  does.

### Raw data (#83)

Every headline number can be recomputed from committed data:

```sh
$PY scripts/coach-eval/rawdata.py rubric --name 2026-12-25-prompt-vN --issue '#NN' --runs vA-split vB-split
$PY scripts/coach-eval/rawdata.py wide --name 2026-12-25-prompt-vN --issue '#NN' --seed NN \
  scripts/coach-eval/.local/diagnose-vA-wide200-sNN.json scripts/coach-eval/.local/diagnose-vB-wide200-sNN.json
$PY scripts/coach-eval/rawdata.py check     # recomputes every file in results/raw/
```

`results/raw/` holds the rubric items (label, case, mode, F/N/C and the scored
text) and the wide samples (shown text, source and every attempt's text and
rejection reasons) for #61, #78, #81 and #83. Swaps, flags and missing
verdicts are recounted with today's counters, so an older number can differ
from what its report printed when a counter has since been widened (the
report says so where it matters).

## Reseeding

- `seed_db.py` is idempotent. Run it again at any time.
- To start clean, run `$PY scripts/coach-eval/seed_db.py --reset`. It deletes
  **only** player2's two eval sessions. The delete cascades to their hands,
  decisions, actions and cached coach texts. Then it seeds again.
- Nothing else in the local DB is touched. XP attempts that were written
  while seeding stay, with their `play_decisions` link set to null, as
  migration 0004's foreign key specifies.
- The local decision ids are written to `.local/decisions.json` (mode 600).
