"""Blind rubric for coach texts (Plan D9).

    python scripts/coach-eval/rubric.py export --runs v1 v2      # results/<date>-<label>.json
    python scripts/coach-eval/rubric.py export --diagnose draft1 draft2   # .local/diagnose-<label>.json
    # hand .local/rubric-blind.md to an INDEPENDENT agent; it writes .local/rubric-scores.json
    python scripts/coach-eval/rubric.py import

Export shuffles every text (seeded) and prints it with its decision facts
and length rule only: no version label, case id, split or mode. The key
that maps item ids back lives in ``.local/rubric-key.json``. Scores are
``{"R001": {"F": 0|1, "N": 0|1, "C": 0|1}, ...}`` for EVERY item:

* F, faithful: the chosen action, the best action and the verdict's reason
  match the facts;
* N, no invented reasons or situations (other players, odds, bluffs, reads,
  table talk, cards or actions not in the facts);
* C, clear plain English at the right length.

Import refuses a partial or malformed file and writes per-label percentages
(also per split) to ``.local/rubric-summary.json``.
"""
from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
DIMENSIONS = ("F", "N", "C")
SPLITS = ("tune", "holdout", "fresh", "fresh81", "fresh83", "wide")
LENGTH_RULE = {"live": "one or two short sentences", "review": "no more than four sentences"}

INSTRUCTIONS = """# Coach text rubric (blind)

Each item below is one short explanation a poker coach wrote about one decision,
with the decision facts the coach was given. Score each item 1 (yes) or 0 (no) on:

- **F, faithful**: what it says about the player's action, the best option and the
  reason for the verdict matches the facts. A wrong action, wrong best option,
  wrong verdict or a reason that contradicts the facts is 0.
- **N, no invented reasons**: it adds nothing the facts do not support: no other
  players (the hand is heads-up), no pot odds, implied odds, bluffs, reads, table
  image or dynamics, no cards or actions that are not in the facts. 0 if it does.
- **C, clear**: plain English a beginner understands, within the length rule. 0 if
  it is confusing, rambling, cut off or too long.

Score every item. Reply with JSON only, in this shape:
{"R001": {"F": 1, "N": 1, "C": 1}, "R002": {"F": 0, "N": 1, "C": 1}}
"""


class RubricError(ValueError):
    pass


def entries_from_run(run: dict, facts: Callable[[str], str]) -> list[dict]:
    out = []
    for case in run["cases"]:
        facts_text = case.get("facts_text")
        for mode in ("live", "review"):
            text = (case.get(mode) or {}).get("text")
            if text:
                out.append({"label": run["label"], "case_id": case["case_id"], "split": case["split"],
                            "mode": mode, "text": text,
                            "facts_text": facts_text or facts(case["case_id"])})
    return out


def export(entries: list[dict], seed: int = 61) -> tuple[str, dict]:
    order = entries[:]
    random.Random(seed).shuffle(order)
    key: dict[str, dict] = {}
    lines = [INSTRUCTIONS, "## Items", ""]
    for n, entry in enumerate(order, 1):
        item_id = f"R{n:03d}"
        key[item_id] = {k: entry[k] for k in ("label", "case_id", "split", "mode")}
        lines += [
            f"### {item_id}",
            "",
            "Facts:",
            "",
            "```",
            entry["facts_text"],
            "```",
            "",
            f"Length rule: {LENGTH_RULE[entry['mode']]}.",
            "",
            f"Text: {entry['text']}",
            "",
        ]
    return "\n".join(lines), key


def _validate(scores: dict, key: dict) -> None:
    if not isinstance(scores, dict):
        raise RubricError("scores must be a JSON object")
    missing = sorted(set(key) - set(scores))
    unknown = sorted(set(scores) - set(key))
    if missing:
        raise RubricError(f"scores missing for {len(missing)} items, e.g. {missing[:5]}")
    if unknown:
        raise RubricError(f"unknown item ids: {unknown[:5]}")
    for item_id, row in scores.items():
        if not isinstance(row, dict) or set(row) != set(DIMENSIONS):
            raise RubricError(f"{item_id}: need exactly F, N and C")
        for dim, value in row.items():
            if isinstance(value, bool) or value not in (0, 1):
                raise RubricError(f"{item_id}.{dim}: must be 0 or 1")


def _pcts(rows: list[dict]) -> dict:
    n = len(rows)
    out = {dim: round(100.0 * sum(r[dim] for r in rows) / n, 1) if n else None for dim in DIMENSIONS}
    out["n"] = n
    return out


def import_scores(scores: dict, key: dict) -> dict:
    _validate(scores, key)
    by_label: dict[str, list] = defaultdict(list)
    by_split: dict[tuple, list] = defaultdict(list)
    for item_id, where in key.items():
        by_label[where["label"]].append(scores[item_id])
        by_split[(where["label"], where["split"])].append(scores[item_id])
    summary = {}
    for label, rows in sorted(by_label.items()):
        block = _pcts(rows)
        block["by_split"] = {split: _pcts(r) for (lab, split), r in sorted(by_split.items()) if lab == label}
        summary[label] = block
    return summary


def _private_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf8")
    path.chmod(0o600)


def main(argv: list[str] | None = None) -> int:

    import casefacts
    import report

    parser = argparse.ArgumentParser(description="Blind rubric export/import.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("--runs", nargs="*", default=[], help="run labels in results/")
    ex.add_argument("--diagnose", nargs="*", default=[], help="labels of .local/diagnose-<label>.json")
    ex.add_argument("--split", choices=SPLITS, help="only this split")
    ex.add_argument("--seed", type=int, default=61)
    im = sub.add_parser("import")
    im.add_argument("--scores", type=Path, default=LOCAL / "rubric-scores.json")
    args = parser.parse_args(argv)

    if args.cmd == "export":
        cases = {c["case_id"]: c for c in json.loads((HERE / "eval-set.json").read_text("utf8"))["cases"]}
        facts = lambda case_id: casefacts.facts_text(cases[case_id])  # noqa: E731
        entries: list[dict] = []
        for label in args.runs:
            entries += entries_from_run(report.load_run(report.find_run(report.RESULTS, label)), facts)
        for label in args.diagnose:
            entries += entries_from_run(json.loads((LOCAL / f"diagnose-{label}.json").read_text("utf8")), facts)
        if args.split:
            entries = [e for e in entries if e["split"] == args.split]
        if not entries:
            raise SystemExit("nothing to export")
        md, key = export(entries, args.seed)
        _private_write(LOCAL / "rubric-blind.md", md)
        _private_write(LOCAL / "rubric-key.json", json.dumps(key, indent=2, sort_keys=True))
        print(f"exported {len(key)} items to .local/rubric-blind.md")
        return 0

    key = json.loads((LOCAL / "rubric-key.json").read_text("utf8"))
    summary = import_scores(json.loads(args.scores.read_text("utf8")), key)
    _private_write(LOCAL / "rubric-summary.json", json.dumps(summary, indent=2, sort_keys=True))
    print(json.dumps({k: {d: v[d] for d in (*DIMENSIONS, "n")} for k, v in summary.items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
