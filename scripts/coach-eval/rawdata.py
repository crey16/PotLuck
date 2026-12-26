"""Raw eval data, committed so the headline numbers can be recomputed (#83, N4).

    python scripts/coach-eval/rawdata.py rubric --name 2026-12-25-prompt-v4 --issue '#83' \\
        --runs v3-fresh83 v4-fresh83 [--key .local/rubric-key.json --scores .local/rubric-scores.json]
    python scripts/coach-eval/rawdata.py wide --name 2026-12-25-prompt-v4 --issue '#83' --seed 83 \\
        .local/diagnose-v3-wide200-s83.json .local/diagnose-v4-wide200-s83.json
    python scripts/coach-eval/rawdata.py check        # recompute every committed file

Until #83, the rubric scores and the wide samples lived only in the
git-ignored ``.local/``, so nobody could recompute them. ``results/raw/``
now holds:

* ``<name>-rubric.json``: every blind item with its label, case, split,
  mode, the scorer's F/N/C and the text that was scored;
* ``<name>-wide-<label>.json``: one in-process wide sample: per decision
  and mode the shown text and source, and per attempt the text, whether it
  grounded and why not, and ``finish_reason``. Prompts, facts text (rebuild
  it with ``build_eval_set.wide_cases``), seeds, timings and token counts
  other than generated tokens are dropped.

Each file stores ``recorded``, the numbers recomputed when it was written,
and the tests recompute them again. Every write goes through
``report.sanitize``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = HERE / "results" / "raw"
LOCAL = HERE / ".local"
RUBRIC_FORMAT = "coach-eval-rubric-raw:v1"
WIDE_FORMAT = "coach-eval-wide-raw:v1"
_ATTEMPT_KEYS = ("ok", "text", "unmatched", "contradictions", "misattributed", "empty",
                 "finish_reason", "generated_tokens")
_CASE_KEYS = ("case_id", "split", "street", "board", "position", "hand_class", "chosen_label",
              "verdict", "chosen_is_best", "facing_bet")


def rubric_raw(key: dict, scores: dict, runs: list[dict], *, issue: str) -> dict:
    """Every blind item joined to its score and the text that was scored."""
    import rubric

    rubric._validate(scores, key)
    texts = {(run["label"], case["case_id"], mode): (case.get(mode) or {}).get("text")
             for run in runs for case in run["cases"] for mode in ("live", "review")}
    items = []
    for item_id in sorted(key):
        where = key[item_id]
        text = texts.get((where["label"], where["case_id"], where["mode"]))
        if text is None:
            raise ValueError(f"{item_id}: no text for {where['label']} {where['case_id']} {where['mode']}")
        items.append({"item": item_id, **{k: where[k] for k in ("label", "case_id", "split", "mode")},
                      **{d: scores[item_id][d] for d in rubric.DIMENSIONS}, "text": text})
    raw = {"format": RUBRIC_FORMAT, "issue": issue, "items": items}
    raw["recorded"] = recompute_rubric(raw)
    return raw


def recompute_rubric(raw: dict) -> dict:
    """Per-label (and per-split) F/N/C percentages, exactly as ``rubric.py import`` gives them."""
    import rubric

    key = {i["item"]: {k: i[k] for k in ("label", "case_id", "split", "mode")} for i in raw["items"]}
    scores = {i["item"]: {d: i[d] for d in rubric.DIMENSIONS} for i in raw["items"]}
    return rubric.import_scores(scores, key)


def wide_raw(diagnose: dict, *, seed: int, issue: str) -> dict:
    cases = []
    for case in diagnose["cases"]:
        row = {k: case[k] for k in _CASE_KEYS if k in case}
        for mode in ("live", "review"):
            entry = case.get(mode)
            if not entry:
                continue
            row[mode] = {"source": entry["source"], "text": entry["text"],
                         "attempts": [{k: a.get(k) for k in _ATTEMPT_KEYS} for a in entry["attempts"]]}
        cases.append(row)
    raw = {"format": WIDE_FORMAT, "issue": issue, "label": diagnose["label"],
           "prompt_version": diagnose["prompt_version"], "seed": seed, "cases": cases}
    raw["recorded"] = recompute_wide(raw)
    return raw


def _pct(n: int, d: int) -> float | None:
    return round(100.0 * n / d, 1) if d else None


def recompute_wide(raw: dict) -> dict:
    """Counts from a wide raw file, with today's swap and flag counters."""
    import flags
    import swaps
    import verdicts

    calls = first = after = template = length = 0
    shown: list[dict] = []
    rejected = {"unmatched": 0, "contradictions": 0, "misattributed": 0, "empty": 0}
    for case in raw["cases"]:
        for mode in ("live", "review"):
            entry = case.get(mode)
            if not entry:
                continue
            calls += 1
            attempts = entry["attempts"]
            first += bool(attempts and attempts[0]["ok"])
            after += entry["source"] in ("llm", "llm_retry")
            template += entry["source"] == "template"
            # As diagnose.py's summary counts it: the last attempt's finish_reason.
            length += bool(attempts) and attempts[-1].get("finish_reason") == "length"
            if attempts:
                for reason in rejected:
                    rejected[reason] += bool(attempts[0].get(reason))
            if entry["source"] != "template":
                shown.append({"text": entry["text"], "chosen_label": case["chosen_label"],
                              "verdict": case["verdict"], "chosen_is_best": case["chosen_is_best"]})
    return {
        "calls": calls,
        "grounded_first": first,
        "grounded_first_pct": _pct(first, calls),
        "grounded_after_retry": after,
        "grounded_after_retry_pct": _pct(after, calls),
        "template": template,
        "length_capped": length,
        "first_try_rejections": rejected,
        "swaps": swaps.count(shown),
        "flags": flags.count(shown),
        "verdicts": verdicts.count(shown),
    }


def write_raw(raw: dict, path: Path) -> Path:
    import report

    text = json.dumps(raw, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    report.sanitize(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf8")
    return path


def main(argv: list[str] | None = None) -> int:
    import report

    parser = argparse.ArgumentParser(description="Commit raw rubric and wide-sample data.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ru = sub.add_parser("rubric")
    ru.add_argument("--name", required=True)
    ru.add_argument("--issue", required=True)
    ru.add_argument("--runs", nargs="+", required=True, help="run labels in results/")
    ru.add_argument("--key", type=Path, default=LOCAL / "rubric-key.json")
    ru.add_argument("--scores", type=Path, default=LOCAL / "rubric-scores.json")
    wi = sub.add_parser("wide")
    wi.add_argument("--name", required=True)
    wi.add_argument("--issue", required=True)
    wi.add_argument("--seed", type=int, required=True)
    wi.add_argument("files", nargs="+", type=Path, help=".local/diagnose-<label>-wide*.json")
    sub.add_parser("check")
    args = parser.parse_args(argv)

    if args.cmd == "rubric":
        runs = [report.load_run(report.find_run(report.RESULTS, label)) for label in args.runs]
        raw = rubric_raw(json.loads(args.key.read_text("utf8")), json.loads(args.scores.read_text("utf8")),
                         runs, issue=args.issue)
        path = write_raw(raw, RAW / f"{args.name}-rubric.json")
        print(f"wrote results/raw/{path.name}: {len(raw['items'])} items")
        return 0
    if args.cmd == "wide":
        for file in args.files:
            raw = wide_raw(json.loads(file.read_text("utf8")), seed=args.seed, issue=args.issue)
            path = write_raw(raw, RAW / f"{args.name}-wide-{raw['label']}.json")
            r = raw["recorded"]
            print(f"wrote results/raw/{path.name}: {r['calls']} calls, first try {r['grounded_first_pct']}%")
        return 0
    for path in sorted(RAW.glob("*.json")):
        raw = json.loads(path.read_text("utf8"))
        got = recompute_rubric(raw) if raw["format"] == RUBRIC_FORMAT else recompute_wide(raw)
        if raw["format"] == RUBRIC_FORMAT:
            summary = {k: {d: v[d] for d in ("F", "N", "C", "n")} for k, v in got.items()}
        else:
            summary = {k: got[k] for k in ("calls", "grounded_first_pct", "grounded_after_retry_pct",
                                           "template", "length_capped", "swaps")}
        print(f"{path.name}: {json.dumps(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
