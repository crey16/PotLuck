"""In-process tuning tool (Plan D9/tuning protocol): see rejected texts and why.

    ENGINE_URL=http://127.0.0.1:8090 python scripts/coach-eval/diagnose.py --label draft1
    python scripts/coach-eval/diagnose.py --label draft1 --wide 200

For each case it does what the service does, without the API or the DB:
``grade_decision`` -> ``facts_from_rows`` -> ``build_messages`` ->
``EngineClient.generate`` (seed 0, then seed 1 on a grounding failure) ->
``clean``/``check`` -> template. Unlike the service it keeps the rejected
texts and the grounding reasons, which the API deliberately never logs.

Numbers from here are for tuning only: final numbers come from
``run_eval.py`` through ``POST /api/coach/explain``. By default only the
tune split is read; the holdout stays unread until the final run. ``--wide``
samples N random decisions over every flop in the pack (seeded, never an
eval-set hand) as an overfitting check.

``ENGINE_API_KEY`` is read from the environment (or ``--key-file``) and never
printed. Output goes to ``.local/diagnose-<label>.json`` (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_eval_set  # noqa: E402
import casefacts  # noqa: E402
import metrics  # noqa: E402
from api.coach.engine import EngineClient  # noqa: E402
from api.coach.grounding import check, clean, template_explanation  # noqa: E402
from api.coach.prompt import PROMPT_VERSION, build_messages, generation_params  # noqa: E402
from api.coach.service import MAX_TEXT_CHARS  # noqa: E402

LOCAL = HERE / ".local"
GENERATE_TIMEOUT_S = 30.0
#: Seeds 200, 78 and 81 have been read (#61, #78, #81); #83 reads seed 83.
DEFAULT_WIDE_SEED = build_eval_set.FRESH83_SEED
SOURCES = ("llm", "llm_retry")


def diagnose_case(case: dict, mode: str, engine: EngineClient, *, timeout: float = GENERATE_TIMEOUT_S) -> dict:
    facts = casefacts.facts_for(case)
    attempts = []
    for attempt, source in enumerate(SOURCES):
        params = generation_params(mode, attempt=attempt)
        start = time.perf_counter()
        reply = engine.generate(build_messages(facts, mode), **params, timeout=timeout)
        raw = reply.text if len(reply.text) <= MAX_TEXT_CHARS else ""
        text = clean(raw, mode)
        result = check(text, facts)
        attempts.append({
            "attempt": attempt,
            "seed": params["seed"],
            "raw": reply.text,
            "text": text,
            "ok": result.ok,
            "unmatched": result.unmatched,
            "contradictions": result.contradictions,
            "misattributed": result.misattributed,
            "empty": result.empty,
            "finish_reason": reply.finish_reason,
            "prompt_tokens": reply.prompt_tokens,
            "cached_tokens": reply.cached_tokens,
            "generated_tokens": reply.generated_tokens,
            "wall_s": round(time.perf_counter() - start, 3),
        })
        if result.ok:
            return {"source": source, "text": text, "attempts": attempts}
    return {"source": "template", "text": template_explanation(facts, mode), "attempts": attempts}


def print_case(case: dict, mode: str, result: dict) -> None:
    head = f"[{case['case_id']} {mode}] {case['street']} {case['verdict']} {case['chosen_label']}"
    print(f"{head} -> {result['source']}")
    for a in result["attempts"]:
        if a["ok"]:
            print(f"  ok   (seed {a['seed']}): {a['text']}")
        else:
            reasons = f"unmatched={a['unmatched']} contradictions={a['contradictions']}"
            if a.get("misattributed"):
                reasons += f" misattributed={a['misattributed']}"
            if a["empty"]:
                reasons += " empty"
            print(f"  REJECTED (seed {a['seed']}, {a['finish_reason']}): {a['text'] or a['raw']!r}")
            print(f"           {reasons}")
    if result["source"] == "template":
        print(f"  template: {result['text']}")


def select_cases(cases: list[dict], split: str) -> list[dict]:
    return cases if split == "all" else [c for c in cases if c["split"] == split]


wide_cases = build_eval_set.wide_cases


def unseen_wide_cases(n: int, *, seed: int, cases: list[dict]) -> list[dict]:
    """A wide sample on hands no eval case and no earlier wide check has used.

    Seeds 200 (#61), 78 (#78) and 81 (#81) have been read: asking for one of
    them rebuilds that sample exactly as it was drawn (``n`` must be 200).
    Any other seed also skips all of them.
    """
    seen = build_eval_set.seen_wide_samples(cases)
    if seed in seen:
        if n != build_eval_set.SEEN_WIDE_N:
            raise SystemExit(f"seed {seed} was a {build_eval_set.SEEN_WIDE_N}-decision sample")
        return seen[seed]
    exclude = {c["source_hand_id"] for c in cases}
    for sample in seen.values():
        exclude |= {c["source_hand_id"] for c in sample}
    return build_eval_set.wide_cases(n, seed=seed, exclude=exclude)


def _sample(case: dict, mode: str, result: dict) -> dict:
    last = result["attempts"][-1] if result["attempts"] else {}
    return {
        "case_id": case["case_id"], "mode": mode, "rep": 1, "status": 200,
        "source": result["source"], "attempts": len(result["attempts"]), "text": result["text"],
        "wall_s": sum(a["wall_s"] for a in result["attempts"]), "elapsed_s": None,
        "street": case["street"], "verdict": case["verdict"], "split": case["split"],
        "chosen_is_best": case["chosen_is_best"], "chosen_label": case["chosen_label"],
        "finish_reason": last.get("finish_reason"),
        "prompt_tokens": last.get("prompt_tokens"), "cached_tokens": last.get("cached_tokens"),
        "generated_tokens": last.get("generated_tokens"), "cached": False,
    }


def first_try_rejections(rows: list[dict], modes: tuple[str, ...]) -> dict:
    """First attempts rejected, by reason (a text can fail for several)."""
    out = {"unmatched": 0, "contradictions": 0, "misattributed": 0, "empty": 0, "calls": 0}
    for row in rows:
        for mode in modes:
            attempts = row[mode]["attempts"]
            if not attempts:
                continue
            out["calls"] += 1
            first = attempts[0]
            for key in ("unmatched", "contradictions", "misattributed", "empty"):
                out[key] += bool(first.get(key))
    return out


def run(cases: list[dict], engine: EngineClient, *, label: str, out: Path,
        modes: tuple[str, ...] = ("live", "review"), echo: bool = True) -> dict:
    import flags
    import swaps
    import verdicts

    rows, samples = [], []
    for case in cases:
        row = {k: case[k] for k in ("case_id", "split", "street", "board", "position", "hand_class",
                                    "chosen_label", "verdict", "chosen_is_best", "facing_bet")}
        row["facts_text"] = casefacts.facts_text(case)
        for mode in modes:
            result = diagnose_case(case, mode, engine)
            if echo:
                print_case(case, mode, result)
            row[mode] = {"text": result["text"], "source": result["source"], "attempts": result["attempts"],
                         "texts_differ": False}
            samples.append(_sample(case, mode, result))
        rows.append(row)
    data = {
        "label": label,
        "prompt_version": PROMPT_VERSION,
        "summary": metrics.block(samples),
        "flags": flags.count([s for s in samples if s["source"] != "template"]),
        "swaps": swaps.count([s for s in samples if s["source"] != "template"]),
        "first_try_rejections": first_try_rejections(rows, modes),
        "verdicts": verdicts.count([s for s in samples if s["source"] != "template"]),
        "cases": rows,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf8")
    out.chmod(0o600)
    return data


def main(argv: list[str] | None = None) -> int:
    from localonly import require_loopback

    parser = argparse.ArgumentParser(description="Diagnose coach texts in-process (tuning only).")
    parser.add_argument("--label", required=True, help="e.g. v1, draft1")
    parser.add_argument("--split", choices=("tune", "holdout", "fresh", "fresh81", "fresh83", "all"),
                        default="tune")
    parser.add_argument("--wide", type=int, default=0, help="N random pack decisions instead")
    parser.add_argument("--wide-seed", type=int, default=DEFAULT_WIDE_SEED,
                        help="seed of the wide sample (200, 78 and 81 rebuild #61's, #78's and #81's "
                        "samples; any other seed skips all three)")
    parser.add_argument("--mode", choices=("live", "review", "both"), default="both")
    parser.add_argument("--engine-url", default=os.environ.get("ENGINE_URL", "http://127.0.0.1:8090"))
    parser.add_argument("--key-file", type=Path, help="file holding ENGINE_API_KEY (mode 600)")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--limit", type=int, help="only the first N cases")
    args = parser.parse_args(argv)

    require_loopback("ENGINE_URL", args.engine_url)
    key = args.key_file.read_text("utf8").strip() if args.key_file else os.environ.get("ENGINE_API_KEY", "")
    if not key:
        raise SystemExit("ENGINE_API_KEY is not set (or pass --key-file)")
    engine = EngineClient(args.engine_url, key)
    all_cases = json.loads((HERE / "eval-set.json").read_text("utf8"))["cases"]
    if args.wide:
        cases = unseen_wide_cases(args.wide, seed=args.wide_seed, cases=all_cases)
        suffix = f"-wide{args.wide}-s{args.wide_seed}"
    else:
        cases = select_cases(all_cases, args.split)
        suffix = "" if args.split == "tune" else f"-{args.split}"
    if args.limit:
        cases = cases[: args.limit]
    modes = ("live", "review") if args.mode == "both" else (args.mode,)
    data = run(cases, engine, label=args.label, out=LOCAL / f"diagnose-{args.label}{suffix}.json",
               modes=modes, echo=not args.quiet)
    s = data["summary"]
    print(f"\n{args.label} ({PROMPT_VERSION}): {s['engine_called']} calls, first try "
          f"{s['grounded_first_pct']}%, after retry {s['grounded_after_retry_pct']}%, "
          f"template {s['template_pct']}%, length-capped {s['finish_length']}; "
          f"flags {data['flags']['flagged_texts']}/{data['flags']['texts']}, "
          f"action swaps {data['swaps']['swapped_texts']}/{data['swaps']['texts']}; "
          f"verdict missing {data['verdicts']['missing_verdict']}/{data['verdicts']['texts']}; "
          f"first tries rejected {data['first_try_rejections']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
