# The PotLuck coach — a plain-English explainer

Epic #52 (roadmap M12A), issues #53-#62. The coach writes a short explanation
of a graded `/play` decision "in player language". The language model it uses
runs in the **inference engine, the repository owner's own separately
developed project** (`~/code/inference-engine`, a C++ server running
SmolLM2-1.7B-Instruct). PotLuck only calls it, and that repo has no poker
logic. **PotLuck's coach code (everything under `api/coach/`,
`lib/play/coach*.ts` and the coach parts of the `/play` components) was built
by AI coding agents** under the owner's direction, like the rest of this
repo. The module docstrings are the reference; this file explains the ideas.

> **Status (2026-12-27): no screen uses this any more.** The notes restated the
> verdict, because the model was given costs but no reasons. Explanations now come
> from code, in [`lib/play/reason.ts`](../../lib/play/reason.ts), and need no
> engine. The routes below still work but have no caller, so the "What the player
> sees" section and `scripts/coach-e2e/` describe the retired screens. The model
> was also tested as a simplifier of the new reasons and
> [did not pass](../../scripts/coach-eval/results/2026-12-27-simplify-reasons.md).

> **Status (2026-12-25): phase 1 complete, local only.** Both surfaces (hand
> review and the live note) are merged and work against the engine on a
> development machine. **Production shows no coach**: it has no `ENGINE_URL`,
> and migration 0017 (the cache table) is applied to the local stack only.
> Hosting the engine is undecided. The end-to-end proof, engine up and down,
> is [`scripts/coach-e2e/`](../../scripts/coach-e2e/README.md): its
> 2026-12-25 run passed all 64 checks
> ([report and screenshots](../../scripts/coach-e2e/results/2026-12-25/report.md)).

## What the player sees

Screenshots from the E2E run:
[live note](../../scripts/coach-e2e/results/2026-12-25/p2-live-note.png),
[review note](../../scripts/coach-e2e/results/2026-12-25/p3-review-note.png),
[coach hidden after the engine stopped](../../scripts/coach-e2e/results/2026-12-25/p4-review-hidden.png),
[network failure](../../scripts/coach-e2e/results/2026-12-25/p5-review-failed.png).

**In hand review** (`/play/history/<hand>`, #59). Under the selected decision
there is an **Explain this decision** button. Clicking it shows
"Explaining…", then a note headed **Coach** with a label:

- **AI-written**, with the footnote "Written by an AI model from this
  decision's graded facts. Its numbers are checked against them." when the
  model wrote it;
- **Summary** when a fixed template wrote it (hover text: "Built from this
  decision's graded facts by a fixed template, not by an AI model").

Ungraded decisions get no button: their only possible text would repeat the
"Not graded" verdict already on screen. If a request fails on the network,
the row says "Couldn't load an explanation right now." with **Try again**.

**During a hand** (`/play`, #60). A header button, **Coach notes: Off/On**,
turns on a one-or-two-sentence note after each graded decision. It is **off by
default** and remembered in the `potluck_coach_live` cookie. The note sits
below the action buttons, so its arrival never moves a button, and nothing in
it takes focus, so the keyboard shortcuts keep working. Play never waits for
it: the note is requested only after the decision is saved, and if decisions
outrun the engine only the newest one is asked about.

## The path of one explanation

```
browser ──/api/coach/explain──▶ Next.js /api rewrite ──▶ FastAPI ──Bearer key──▶ engine
        ◀──{text, source, ai, cached}──────────────────────────────────────────┘
```

1. The browser posts `{decision_id, mode}` (`mode` is `live` or `review`) with
   the player's Supabase token. That is all it ever sends.
2. FastAPI (`api/coach/routes.py`, `api/coach/service.py`) checks the decision
   belongs to the caller, reads its stored grading rows and turns them into
   **facts** (below).
3. It asks the engine, server-side, with the key in an `Authorization` header.
   **The browser never learns the engine's address or key.** The engine
   client (`api/coach/engine.py`) ignores proxy settings and never follows
   redirects, so the key cannot be sent anywhere but `ENGINE_URL`.
4. The reply is checked (**grounding**), stored in the cache and returned with
   `source` (`llm`, `llm_retry` or `template`), `ai` and `cached`.

`GET /api/coach/status` answers only `{"available": true|false}` for a
signed-in user, so the page can decide whether to draw any coach at all.

## The facts contract

`api/coach/facts.py` builds a frozen `DecisionFacts` from the stored rows,
and that is **all** the model ever sees: street, board, hand class, position,
pot, to-call, equity, verdict, grading source and each action's frequency and
EV loss. The rules:

- **Unknown is never zero.** A value that was not stored is `None`, and
  nothing is derived (no "obviously 4bb" preflop pot, no absolute EV).
- **EV is citable only when the solver graded the decision.** For a
  reference-graded or ungraded decision the prompt says the EV is unknown
  and shows no frequency, loss or "best" option, and its final instruction
  says "Do not name any other option".
- **Numbers render exactly as the review table renders them** (two decimals
  for losses, one for pots and percentages, JavaScript's rounding), because
  the player reads the coach next to that table.

The prompt (`api/coach/prompt.py`) is one fixed system message, identical for
every request so the engine's prefix cache reuses it, plus a user message
holding only the facts and a final instruction. Since v2 (#78) that
instruction says what to cover: what the player did, the verdict and the
reason in the Why line. When EV is known and the player's action was not
best, it also names the solver's best option, e.g. "the solver's best option
was Call, not Fold". Since v3 (#81) the instruction opens with the player's
action and the verdict in words ("tell the player that they bet 6bb and that
this was a blunder"), no longer adds "not Fold", and ends "Add no other
reason". When the player's action was best, the Why line also names the
cheapest other option and its cost ("Fold would cost 2.07bb"), so the model has
a real fact to explain. A v4 draft (#83) that reworded this line ("it saves
2.07bb compared with Fold") and listed the verdict separately was measured and
not shipped: it grounded more often, but a blind rubric on fresh hands scored it
lower, because it more often wrote "the best option was Fold, as it costs
0.95bb" (the player's own cost put on the best option). See
`scripts/coach-eval/results/2026-12-25-prompt-v4.md`. Live notes may run to 64 tokens, reviews to 120.

## Grounding, retry, template

A small model makes mistakes with numbers, so nothing it writes is shown
unchecked (`api/coach/grounding.py`):

1. Every number in the reply must equal one of the decision's facts, with the
   right unit (a percentage against equity or a frequency, big blinds against
   pots and losses). Card names, hand notation and poker jargon ("3-bet",
   "two pair") are not counted as numbers. The reply also must not contradict
   the verdict (calling a blunder "correct", for example). Since #83 a cost
   must also sit on the right option: if a number is what *another* option
   costs (and nothing else that is shown), the sentence it is in must name that
   option, so "You raised to 2.5bb, the best option, costing 0.82bb" (0.82bb
   being Fold's cost) is rejected. An option named only after "more than" does
   not count, so "Call, costing 0.91bb more than Fold" is rejected too. The
   check is deliberately narrow: on the 2,581 earlier eval texts it flagged
   46, and every one we read put a cost on the wrong option. Its known
   false positive (the option named only in the previous sentence) costs one
   retry, at worst the template. It only covers costs of options that are
   neither chosen nor best, so "the best option was Fold, as it costs 0.95bb"
   (the player's own cost) still passes.
2. If it fails, **one retry** runs with a new seed (same seed would repeat the
   same text).
3. If that fails too, a **deterministic template** built only from the facts
   is used. It always passes, and it is labelled **Summary**, never
   AI-written.

The label rule is conservative (`lib/play/coach.ts`): if either `source` or
`ai` says a model wrote it, it says AI-written. Showing model text as non-AI
is the one mistake the label must never make.

## The cache (migration 0017)

`coach_explanations` stores one row per **(decision, mode, prompt version,
model)**. A second view of the same decision is served from it with
`cached:true`, without calling the engine, even if the engine is down. Bumping
`PROMPT_VERSION` or changing `ENGINE_MODEL` changes the key, so old text is
never reused. Template answers are stored too, except when the retry failed
or ran out of time (a later call might get a model answer). **An outage is never
cached**: a 503 writes nothing. The table is read-only to players (they can
read their own rows); only the API writes it, and deleting a decision, hand,
session or account deletes its explanations.

## Time budgets

| Budget | Value | Why |
|---|---|---|
| Live note, whole server call | 3 s | it must arrive while the player still cares |
| Review, whole server call | 8 s | fits inside Vercel's 10 s function limit with room for auth and the database |
| Live client timeout | 6 s | the server's 3 s plus auth and a cold start |
| Review client timeout | 15 s | the server's 8 s, retry included, plus a cold start |
| Status probe trusted | 15 s healthy, 5 s down | one `/health` call per window, not per page |
| Live re-check after a loss | 30 s | the first hand dealt 30 s after a 503 asks status again |

Each request has a fixed budget, and parallel requests on one local engine
slow each other into timeouts (every timeout is a 503, and a 503 hides the
coach). So each page sends **one coach request at a time**: review requests
queue, and the live note keeps only the newest pending one. On the development
CPU, with prompt v3 on #81's fresh holdout, the server time for a live note
was 1.14 s at p50 and 1.47 s at p95, and for a review 1.18 s and 1.50 s, well
inside both budgets (v2 on #78's holdout: 1.21/1.45 s live, 1.28/1.55 s review). With v1 in #61's eval it was 1.14/1.43 s live and
1.67/2.56 s review. A cold
first call takes about 2.7 s, which is why the E2E warms the engine up first.

## When the coach hides

The coach is either useful or invisible; it never shows an error banner.

- `ENGINE_URL` unset, empty or malformed: status is `false`, explain is an
  instant 503 before any database access, and nothing is drawn. **This is
  production.**
- The engine is down, busy, too slow, or its key is wrong: explain returns 503
  `{"reason":"coach_unavailable"}` and the page removes every coach control.
- A 401 (signed out) is treated the same way.

**Accepted limitations** (epic #52; the E2E confirms each as documented):

- **L1.** Status keeps saying "available" for up to 15 s after the engine
  dies. The first explain in that window gets a 503, and the coach hides
  cleanly.
- **L2.** An engine slower than about 2.7 s per live note gets a 503, which
  hides the toggle for at least 30 s.
- **L3.** If the engine is down when `/play` loads, the toggle does not come
  back without a reload (the 30 s re-check only follows a loss mid-session).
- **L4.** N identical explain requests arriving at once make N engine calls
  (one row is stored).

## Configuration

All three are **server only**; none may ever take the `NEXT_PUBLIC_` prefix.

| Variable | Meaning |
|---|---|
| `ENGINE_URL` | `http(s)://host[:port]`, locally `http://127.0.0.1:8090`. Unset means the coach is hidden and no connection is opened. |
| `ENGINE_API_KEY` | The key the engine reads through `--api-key-env`. Sent as a Bearer token on every request, `/health` included. Never logged. |
| `ENGINE_MODEL` | Optional cache label, default `smollm2-1.7b-instruct-q8`. Change it when the model changes. |

Locally they are **exported for a run**, never written to `.env.localdev`
(`dev.sh` refuses if they are there):

```sh
cd ~/code/inference-engine
ENGINE_API_KEY=... ./build/engine serve models/smollm2-1.7b-instruct-q8 \
    --port 8090 --api-key-env ENGINE_API_KEY
# in PotLuck:
ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY=... npm run dev:local
```

The API logs one JSON line per explanation to stderr (`coach explanation`,
with source, cached, attempts, elapsed time and token counts). It never logs
the prompt, the model's text, the user id or the key.

## How it is tested

- **Unit tests, no engine needed:** `api/test_coach_*.py` run against
  `api/coach/testing.py`'s `FakeEngine`, a real local HTTP server that mimics
  the engine's documented API, including its errors. The client side has
  `lib/play/coach.test.ts`, `lib/play/coachLive.test.ts` and component tests.
  All run in CI.
- **The eval (#61, #78, #81):** real decisions, each sent to the real engine three
  times per mode and scored for grounding, retries, templates and latency,
  plus a blind rubric by an independent reviewer
  ([`scripts/coach-eval/`](../../scripts/coach-eval/README.md)).
  - **Prompt v1** ([#61 results](../../scripts/coach-eval/results/2026-12-25.md)):
    - on 30 decisions it was grounded on the first try 96.7% live and 93.3% in review;
    - the rubric scored only 58% of its texts faithful to the facts and 42% free of invented reasons: safe numbers, thin or made-up reasoning;
    - a tuned prompt was not shipped, because it broke the unknown-EV rule.
  - **Prompt v2** ([#78 results](../../scripts/coach-eval/results/2026-12-25-prompt-v2.md)):
    - the final instruction now says exactly what to cover, and names the solver's best option only when EV is known and the player's action was not best;
    - on a fresh 30-decision holdout, against v1: grounded after the retry 96.7% → 100%, template fallback 3.3% → 0%, rubric faithful 50% → 87%, free of invented reasons 30% → 90%, clear 38% → 65%;
    - it still sometimes says the player checked when they bet, and sometimes pads a correct play with "pot odds".
  - **Prompt v3** ([#81 results](../../scripts/coach-eval/results/2026-12-25-prompt-v3.md), current):
    - the player's action and the verdict open the final instruction, every instruction ends "Add no other reason", and a best action's Why line names the next option's cost;
    - on a second fresh holdout (`fresh81`), against v2: still 100% grounded, action swaps 4/60 → 0/60, rubric faithful 83% → 85%, free of invented reasons 83% → 93%, clear 62% → 75%; on 200 unseen decisions, swaps fell from 66 to 0;
    - it sometimes reads the solver frequency as the reason ("0%, making it the best option") or puts the next option's cost on the best one.
- **The end-to-end run (#62):** the real engine, `dev:local` and Chrome, with
  the engine up, stopped, restarted and unconfigured
  ([`scripts/coach-e2e/`](../../scripts/coach-e2e/README.md)). Manual, not in CI.

## Alternatives considered

- **The browser calling the engine directly.** Rejected: it would expose the
  engine's address and key, and nothing could check the numbers before the
  player saw them.
- **Explaining every decision when the review opens.** Rejected for an
  on-demand button: most decisions are never read, and each one costs an
  engine call of a few seconds.
- **Streaming the text as it is written (SSE).** Skipped: grounding must see
  the whole reply before any of it is shown, because a streamed wrong number
  cannot be taken back.
- **A checkbox for the live toggle.** Rejected for a button: the keyboard
  handler ignores key presses aimed at form inputs, so a focused checkbox
  would swallow the 1-4/F/C/N shortcuts.

## Not done yet

- **Hosting the engine** for production (probably a free cloud VM; undecided).
- **Applying 0017 to production**, which needs the owner's explicit approval.
- **Engine metrics** (`potluck_engine_*`), waiting on an edit to
  `infra/metrics-contract.md`.
- **Phase 2, persona play**, gated on the M9 runtime sampler, bot frequencies
  in the solver exports and grading for off-script lines. A roadmap note only.
