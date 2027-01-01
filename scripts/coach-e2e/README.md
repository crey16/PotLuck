# Coach end-to-end run (#62)

> **Retired 2026-12-27.** The screens this run drives were replaced by code-written
> explanations (`lib/play/reason.ts`). Kept as the record of the 2026-12-25 run.

One script that drives the **real** inference engine, `npm run dev:local` and
a real browser (installed Google Chrome, through `playwright-core`) through
the coach with the engine up, stopped, restarted and unconfigured. It checks
what the player sees, what the browser sends and what lands in the local
database, then writes a report and screenshots to `results/<date>/`.

It is not in CI: it needs the engine, Docker and Chrome on this machine. Its
pure helpers and guards have their own tests, `npm run test:coach-e2e` (no
Docker, engine or browser), which CI does not run either.

What the coach is and why it behaves this way: [`api/coach/EXPLAINER.md`](../../api/coach/EXPLAINER.md).

## Before you run it

- **A quiet machine.** Live notes have a 3 s server budget against about
  1.1 s typical engine time, so a busy CPU turns notes into 503s and hides the
  toggle (limitation L2). Stop k3d, solver batches and any coach eval
  (`scripts/coach-eval` also uses ports 8011 and 8090). `run.sh` warns when
  the 1-minute load average is 3 or more; the report records it.
- **The local stack is up with 0017 applied:** `npm run localdb:up`, then if
  needed `bash scripts/localdb/apply-migration.sh supabase/migrations/0017_m12a_coach_explanations.sql`.
- **No `dev:local` running anywhere** (ports 3100 and 8011), and nothing on 8090.
- **The engine is built** in its own checkout (`~/code/inference-engine`, or
  set `COACH_E2E_ENGINE_DIR`): `build/engine` and
  `models/smollm2-1.7b-instruct-q8/`. This script never builds or edits that
  repo.
- `npm ci` (for `playwright-core`) and Google Chrome installed. To use
  another Chrome or Chromium binary, set `COACH_E2E_CHROME=<path>`.
- **Do not export `ENGINE_URL` or `ENGINE_API_KEY`**, and do not put them in
  `.env.localdev`: the run starts its own engine with a fresh key.

## Run

```sh
bash scripts/coach-e2e/run.sh          # about 10-15 minutes
COACH_E2E_HEADED=1 bash scripts/coach-e2e/run.sh   # watch the browser
```

`run.sh` only checks and hands over. It refuses (exit 2, nothing started)
when the production guard fails, when `ENGINE_*` is exported or in
`.env.localdev`, when the engine or model is missing, when a port is busy, or
when the local stack or `coach_explanations` is missing. It writes a fresh
key to `.local/engine.key` (mode 600; never printed, never in an argv) and
runs `e2e.mjs`.

## What each phase proves

| Phase | Engine | What happens | What must hold |
|---|---|---|---|
| P1 | up | A throwaway user signs in and plays a hand with live notes **off** | Status is exactly `{available:true}`. The toggle reads "Coach notes: Off". **Zero** explain requests, no note. |
| P2 | up | Toggle on, reload, play a hand at a normal pace, one fast by keyboard, and toggle off mid-hand | The cookie survives the reload. One live explain per graded decision, each sent after its decision was saved. Each note's tag matches its response (`llm`/`llm_retry` → "AI-written", `template` → "Summary"). Fast play is never blocked and shows only the latest decision's note. Off hides the note at once and sends nothing more. |
| P3 | up | Hand review: explain 3-4 decisions, revisit one, reload and explain it again | "Explaining…" then a note whose label and footnote match. Requests never overlap. A revisit sends nothing. After a reload the answer is `cached:true`. The local `coach_explanations` rows match the answers, by mode, under the current prompt version. |
| P4 | **stopped** | SIGTERM the engine with a `/play` tab mid-hand and a review tab open, then open fresh tabs | The review's Explain gets a 503 and every coach control disappears, with no error text (L1). The live note gets a 503 and the toggle disappears, but every decision still saves and the next hand deals. Fresh tabs show no coach at all. No row is written for the outage. |
| P5 | restarted | Start the engine again | After a reload the review button is back: an earlier decision is `cached:true`, a new one is fresh. The `/play` tab gets its toggle back on the first hand dealt at least 30 s after its 503, still On. A tab loaded while the engine was down stays hidden until a reload (L3). A simulated network failure shows "Couldn't load an explanation right now." and **Try again**. |
| P6 | running, but **`ENGINE_URL` unset** | Restart `dev:local` without `ENGINE_*` | Status `{available:false}`, no toggle even with the cookie at 1, zero explain calls, no Explain button, and a direct `POST /api/coach/explain` is an instant 503. This is production's state. |
| P7 | – | Cleanup, always (also after a failure or Ctrl-C) | The throwaway user is deleted and every one of its rows goes with it. The two shared test users are unchanged. The key file is gone and ports 3100, 8011 and 8090 are free. The local stack keeps running (other worktrees share it). |

Across the whole run: the browser contacts only `http://localhost:3100` and
the local Supabase (`http://127.0.0.1:54321`), **never** the engine or a
`*.supabase.co` host; the key is in no response the browser got, in no file
of the browser bundle (`.next/dev/static` under `next dev`), and not in the
`dev:local` log; "8090" is in no file of the bundle; no model text is in the
API log.

## Reading the report

`results/<date>/report.md` has one row per check, the client-observed
latencies (live, review, cached review, and the 503 after the stop), the load
average at start and end, the accepted limitations as observed, the API log
counts by source, and links to the screenshots. `report.json` has the same
data. Both pass a sanitizer before they are written: no emails, ids, tokens,
home paths or local user and host names. The screenshots show only the
throwaway username.

Accepted limitations (epic #52), which the run confirms rather than fails on:

- **L1:** status keeps saying "available" for up to 15 s after the engine dies.
  The first explain then gets a 503 and the coach hides cleanly.
- **L2:** an engine slower than about 2.7 s per live note gets a 503, which hides
  the toggle for at least 30 s.
- **L3:** if the engine is down when `/play` loads, the toggle does not come
  back without a reload.
- **L4:** N identical explains sent at once make N engine calls (not exercised).

Logs from the run stay in `.local/` (git-ignored): `engine-N.log` and
`dev-<phase>.log`.

## If a run was killed with SIGKILL

Cleanup could not run. Stop what is left (`lsof -i :3100 -i :8011 -i :8090`),
delete `.local/engine.key`, and remove the leftover throwaway user (its email
starts with `coach-e2e-`). Deleting it removes all of its rows:

```sh
docker exec supabase_db_potluck-local psql -U postgres -c \
  "delete from auth.users where email like 'coach-e2e-%@potluck.local'"
```

## Runs

| Date | Result | Notes |
|---|---|---|
| 2026-12-25 | [64/64 pass](results/2026-12-25/report.md) | prompt `coach-prompt:v1`; load average about 5; no template answer occurred, so there is no "Summary" screenshot |

## Files

| File | What it does |
|---|---|
| `run.sh` | Guards, fresh key, hands over to `e2e.mjs` |
| `e2e.mjs` | Processes, throwaway user, browser, phases P1-P7, cleanup, report |
| `lib.mjs` | Pure helpers: origin check, label match, log parsing, sanitizer, report |
| `run.test.sh`, `lib.test.mjs` | Their tests: `npm run test:coach-e2e` (no Docker, engine or browser) |
| `results/<date>/` | Committed evidence from a run |
