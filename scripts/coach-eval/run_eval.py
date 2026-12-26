"""Run the coach eval through ``POST /api/coach/explain`` (Plan D5-D8, D10).

    python scripts/coach-eval/run_eval.py --label v1 --reps 3 [--quiet-window]

Needs: the local stack (``npm run localdb:up``), the engine, the API from
``serve-api.sh`` (no reload, stderr in ``.local/api-*.log``) and a seeded
eval set (``seed_db.py``). Everything is loopback-only.

With ``--manage-engine`` the harness starts the engine itself and restarts
it before every pass, then warms it up with one call in that pass's mode on
a non-eval decision (excluded). Every measured call then finds only the
shared system prompt in the engine's prefix cache, never its own decision's
prompt from an earlier pass, so review latency does not ride on live's.

Order (D6/D7): one warm-up live call on a non-eval decision (excluded); then
for each rep, delete the eval user's cache rows for the current
``PROMPT_VERSION`` and call every case in live mode (seeded order A), then
every case in review mode (order B, never A), so review never rides on
live's per-decision prefix cache. Any first-pass reply with ``cached=true``
aborts the run. Then one cache-hit pass, reported separately. Calls are
strictly serial and each carries ``x-request-id: ce-<run>-<case>-<mode>-<rep>``,
which joins it to the server's ``coach explanation`` log line.

Results (``results/<date>-<label>.{json,md}``) hold no decision or user ids.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import secrets
import subprocess
import sys
from collections.abc import Callable
from datetime import date as date_cls
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import flags as flags_mod  # noqa: E402
import logparse  # noqa: E402
import metrics  # noqa: E402
import report  # noqa: E402

EVAL_SET = HERE / "eval-set.json"
LOCAL = HERE / ".local"
HARDWARE = "Apple M4 Pro, CPU only"
MODES = ("live", "review")
_CASE_KEYS = ("case_id", "split", "street", "board", "position", "hand_class", "chosen_label",
              "verdict", "chosen_is_best", "facing_bet")
_LOG_KEYS = ("attempts", "elapsed_s", "prompt_tokens", "cached_tokens", "generated_tokens", "finish_reason")


class CacheNotCleared(RuntimeError):
    """A first-pass reply came from the cache: the numbers would be wrong."""


class SeedMissing(RuntimeError):
    """A seeded decision is gone (404): something deleted the eval user's rows."""


def _check_found(result, what: str) -> None:
    if result.status == 404:
        raise SeedMissing(f"{what}: decision not found - rerun seed_db.py (and stop whatever "
                          "is deleting the eval user's play rows)")


SPLITS = ("all", "61", "tune", "holdout", "fresh", "fresh81", "fresh83")


def select_split(cases: list[dict], split: str) -> list[dict]:
    """``all``; ``61`` (#61's 30 cases, tune + holdout); or one split by name."""
    if split == "all":
        return cases
    if split == "61":
        return [c for c in cases if c["split"] in ("tune", "holdout")]
    return [c for c in cases if c["split"] == split]


def orders(cases: list[dict], seed: str) -> tuple[list[dict], list[dict]]:
    a, b = cases[:], cases[:]
    random.Random(f"{seed}:A").shuffle(a)
    random.Random(f"{seed}:B").shuffle(b)
    if [c["case_id"] for c in a] == [c["case_id"] for c in b]:
        b = b[1:] + b[:1]
    return a, b


def run(*, cases: list[dict], decisions: dict[str, str], warmup_decision_id: str, client,
        read_events: Callable[[], list[dict]], clear_cache: Callable[[list[str]], int], reps: int,
        label: str, date: str, run_id: str, metadata: dict, results: Path,
        loadavg: Callable[[], float], seed: str = "61", echo: bool = True,
        restart_engine: Callable[[], None] | None = None) -> dict:
    say = print if echo else (lambda *a, **k: None)
    meta = dict(metadata)
    meta.update(
        reps=reps,
        run_id=run_id,
        eval_set_sha256=hashlib.sha256(EVAL_SET.read_bytes()).hexdigest()[:16],
        cases=len(cases),
        load_before=round(loadavg(), 2),
        started_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    by_id = {c["case_id"]: c for c in cases}

    meta["engine_restart_per_pass"] = restart_engine is not None
    all_ids = [*decisions.values(), warmup_decision_id]

    def warm_up(mode: str, tag: str) -> None:
        warm = client.explain(warmup_decision_id, mode, f"ce-{run_id}-warmup-{mode}-{tag}")
        _check_found(warm, "warm-up")
        say(f"warm-up {mode}: {warm.status} in {warm.wall_s:.2f}s (excluded)")

    if restart_engine is None:
        warm_up("live", "0")

    calls: list[dict] = []
    resets: list[int] = []
    order_a, order_b = orders(cases, seed)
    for rep in range(1, reps + 1):
        deleted = clear_cache(all_ids)
        resets.append(deleted)
        say(f"rep {rep}: cleared {deleted} cached rows")
        for mode, order in (("live", order_a), ("review", order_b)):
            if restart_engine is not None:
                # A cold engine per pass: no decision's prompt is in the prefix
                # cache, only the shared system prompt after the warm-up.
                restart_engine()
                clear_cache([warmup_decision_id])
                warm_up(mode, str(rep))
            for case in order:
                rid = f"ce-{run_id}-{case['case_id']}-{mode}-{rep}"
                result = client.explain(decisions[case["case_id"]], mode, rid)
                _check_found(result, f"{case['case_id']} {mode} rep {rep}")
                body = result.body if isinstance(result.body, dict) else {}
                if result.status == 200 and body.get("cached"):
                    raise CacheNotCleared(f"{case['case_id']} {mode} rep {rep} came from the cache")
                calls.append({"rid": rid, "case_id": case["case_id"], "mode": mode, "rep": rep,
                              "decision_id": decisions[case["case_id"]], "status": result.status,
                              "body": body, "wall_s": round(result.wall_s, 3)})
            say(f"rep {rep} {mode}: {len(order)} calls")

    hits = []
    for case in order_a:
        for mode in MODES:
            result = client.explain(decisions[case["case_id"]], mode, f"ce-{run_id}-{case['case_id']}-{mode}-hit")
            _check_found(result, f"{case['case_id']} {mode} cache-hit pass")
            body = result.body if isinstance(result.body, dict) else {}
            hits.append({"cached": result.status == 200 and bool(body.get("cached")), "wall_s": result.wall_s})
    meta["load_after"] = round(loadavg(), 2)

    joined = logparse.join(calls, read_events())
    samples = []
    for call in calls:
        case = by_id[call["case_id"]]
        log = joined[call["rid"]]
        event = log["explanation"] or {}
        body = call["body"]
        sample = {
            "case_id": call["case_id"], "mode": call["mode"], "rep": call["rep"], "status": call["status"],
            "source": body.get("source"), "cached": body.get("cached"), "text": body.get("text"),
            "wall_s": call["wall_s"], "street": case["street"], "verdict": case["verdict"],
            "split": case["split"], "chosen_is_best": case["chosen_is_best"],
            "grounding_failures": [
                {k: f.get(k) for k in ("attempt", "unmatched", "contradictions", "misattributed")}
                for f in log["grounding_failures"]
            ],
            "unavailable_error": (log["unavailable"] or {}).get("error"),
        }
        sample.update({k: event.get(k) for k in _LOG_KEYS})
        samples.append(sample)

    rows = []
    for case in cases:
        row = {k: case[k] for k in _CASE_KEYS}
        for mode in MODES:
            mine = [s for s in samples if s["case_id"] == case["case_id"] and s["mode"] == mode]
            first = mine[0] if mine else {}
            texts = {s["text"] for s in mine if s["status"] == 200}
            row[mode] = {"text": first.get("text"), "source": first.get("source"),
                         "status": first.get("status"), "texts_differ": len(texts) > 1}
        rows.append(row)

    model_texts = [{"text": r[m]["text"], "verdict": r["verdict"], "chosen_is_best": r["chosen_is_best"]}
                   for r in rows for m in MODES if r[m]["source"] in ("llm", "llm_retry")]
    out = {
        "label": label,
        "date": date,
        "metadata": meta,
        "cache_reset_rows": resets,
        "summary": metrics.summarize(samples),
        "cache_hit": {
            "calls": len(hits),
            "cached": sum(h["cached"] for h in hits),
            "wall_p50": metrics.nearest_rank([h["wall_s"] for h in hits], 50),
            "wall_p95": metrics.nearest_rank([h["wall_s"] for h in hits], 95),
        },
        "flags": flags_mod.count(model_texts),
        "cases": rows,
        "samples": samples,
    }
    json_path, md_path = report.write_run(out, results)
    say(f"wrote results/{json_path.name} and {md_path.name}")
    return out


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _engine_health(url: str, key: str) -> dict:
    """The engine's /health (needs the key); {} if unreachable. Key never shown."""
    import urllib.request

    from localonly import require_loopback

    require_loopback("ENGINE_URL", url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{url.rstrip('/')}/health")
    if key:
        req.add_header("authorization", f"Bearer {key}")
    try:
        with opener.open(req, timeout=2) as resp:
            return json.loads(resp.read())
    except Exception:  # noqa: BLE001
        return {}


def _latest_log() -> Path | None:
    logs = sorted(LOCAL.glob("api-*.log"), key=lambda p: p.stat().st_mtime)
    return logs[-1] if logs else None


def main(argv: list[str] | None = None) -> int:
    from api.coach.prompt import PROMPT_VERSION
    from api.coach.service import engine_model
    from client import ApiClient
    from localonly import USERS_ENV, app_root, load_localdev, load_player

    parser = argparse.ArgumentParser(description="Run the coach eval through the API (local only).")
    parser.add_argument("--label", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--api", default="http://127.0.0.1:8011")
    parser.add_argument("--engine-url", default=os.environ.get("ENGINE_URL", "http://127.0.0.1:8090"))
    parser.add_argument("--engine-threads", type=int, default=8)
    parser.add_argument("--key-file", type=Path, default=LOCAL / "engine.key",
                        help="ENGINE_API_KEY for the engine's /health (else the env var)")
    parser.add_argument("--api-log", type=Path, help="default: newest .local/api-*.log")
    parser.add_argument("--quiet-window", action="store_true", help="this run is in the quiet window")
    parser.add_argument("--date", default=date_cls.today().isoformat())
    parser.add_argument("--manage-engine", action="store_true",
                        help="start the engine here and restart it before every pass (cold prefix cache)")
    parser.add_argument("--split", choices=SPLITS, default="all",
                        help="which cases to measure (#78 shipped on 'fresh', #81 on 'fresh81', #83 measures on 'fresh83')")
    parser.add_argument("--limit", type=int, help="smoke check: only the first N cases")
    parser.add_argument("--results-dir", type=Path, default=report.RESULTS,
                        help="smoke checks should write to .local/, not results/")
    args = parser.parse_args(argv)

    env = load_localdev(app_root())
    client = ApiClient(api_url=args.api, supabase_url=env["SUPABASE_URL"],
                       anon_key=env["NEXT_PUBLIC_SUPABASE_ANON_KEY"])
    client.login(load_player(USERS_ENV, 2))
    seeded = json.loads((LOCAL / "decisions.json").read_text("utf8"))
    log_path = args.api_log or _latest_log()
    if log_path is None:
        raise SystemExit("no .local/api-*.log: start the API with serve-api.sh")
    key = os.environ.get("ENGINE_API_KEY") or (
        args.key_file.read_text("utf8").strip() if args.key_file.exists() else "")
    proc = None
    if args.manage_engine:
        import engine_proc

        if not key:
            raise SystemExit("--manage-engine needs the key in --key-file or ENGINE_API_KEY")
        proc = engine_proc.EngineProcess(key=key, log=LOCAL / f"engine-{args.label}.log",
                                         port=int(args.engine_url.rsplit(":", 1)[1].split("/")[0]))
        proc.start()
    status = client.coach_status()
    if status.status != 200 or not (status.body or {}).get("available"):
        if proc is not None:
            proc.stop()
        raise SystemExit("the API says the coach is unavailable: start the engine and serve-api.sh")
    health = _engine_health(args.engine_url, key)
    user_id = client.user_id()
    metadata = {
        "git_sha": _git_sha(),
        "prompt_version": PROMPT_VERSION,
        "model": engine_model(),
        "engine_threads": args.engine_threads,
        "engine_max_batch": health.get("max_batch"),
        "hardware": HARDWARE,
        "quiet_window": args.quiet_window,
    }
    decisions = {k: v["decision_id"] for k, v in seeded["cases"].items()}
    cases = select_split(json.loads(EVAL_SET.read_text("utf8"))["cases"], args.split)
    if args.limit:
        cases = cases[: args.limit]
    metadata["split"] = args.split
    unseeded = [c["case_id"] for c in cases if c["case_id"] not in decisions]
    if unseeded:
        raise SystemExit(f"{len(unseeded)} cases are not seeded (e.g. {unseeded[0]}): run seed_db.py first")
    decisions = {c["case_id"]: decisions[c["case_id"]] for c in cases}
    try:
        _run_main(args, cases, decisions, seeded, client, log_path, env, user_id, metadata, proc)
    finally:
        if proc is not None:
            proc.stop()
    return 0


def _run_main(args, cases, decisions, seeded, client, log_path, env, user_id, metadata, proc) -> None:
    import cache
    from api.coach.prompt import PROMPT_VERSION

    run(
        cases=cases,
        decisions=decisions,
        warmup_decision_id=seeded["warmup_decision_id"],
        client=client,
        read_events=lambda: logparse.read_events(log_path),
        clear_cache=lambda ids: cache.delete_eval_rows(env["DATABASE_URL"], user_id, PROMPT_VERSION, ids),
        reps=args.reps,
        label=args.label,
        date=args.date,
        run_id=secrets.token_hex(4),
        metadata=metadata,
        results=args.results_dir,
        loadavg=lambda: os.getloadavg()[0],
        restart_engine=proc.restart if proc is not None else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
