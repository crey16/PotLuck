"""Write coach eval results (Plan D10) and the before/after report.

    python scripts/coach-eval/report.py --before v1 --after v2 [--rubric .local/rubric-scores.json]

Each run is ``results/<date>-<label>.json`` (the data) and ``.md`` (the
same, readable). The final report ``results/<date>.md`` puts the two runs
side by side with the rubric, the flags, every sample text with its case
facts, the run metadata and the known limits.

Everything written here goes through ``sanitize``: no emails, UUIDs (so no
user or decision ids), home paths, test-user names, JWT-looking strings, and
not the local username or hostname. A leak raises ``SanitizerError`` and
nothing is written.
"""
from __future__ import annotations

import argparse
import getpass
import json
import re
import socket
from datetime import date as date_cls
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"

KNOWN_LIMITS = (
    "Grounding (#56) matches numbers by value only: a fact number used for the wrong thing passes.",
    "On a pocket-pair hand a value can hide after ':' (e.g. 'The pot: 22.' on hand 22).",
    "'Equity aside, it costs 0.541.' passes when 0.541 is exactly the equity value.",
    "Non-English or Roman-numeral number words are not checked.",
    "Verdict phrasing that carries no value is not checked beyond the contradiction list.",
    "Invented reasons without numbers pass grounding; the flags and the rubric measure them instead.",
    "ungraded and reference-graded decisions are not in the scored set: the play API cannot produce "
    "them honestly and the service answers ungraded with the template without calling the engine.",
    "One machine (Apple M4 Pro, CPU only); latency depends on what else runs.",
)


class SanitizerError(ValueError):
    pass


_RULES = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("uuid", re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)),
    ("home path", re.compile(r"/(?:Users|home)/[^/\s]+")),
    ("test user", re.compile(r"\bplayer[12]\b", re.I)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")),
)


def _local_words() -> list[str]:
    words = []
    try:
        words.append(getpass.getuser())
    except Exception:  # noqa: BLE001 - no user is fine
        pass
    host = socket.gethostname().split(".")[0]
    if host:
        words.append(host)
    return [w for w in words if len(w) >= 3]


def sanitize(text: str, extra: list[str] | None = None) -> None:
    for name, pattern in _RULES:
        if pattern.search(text):
            raise SanitizerError(f"refusing to write: output contains a {name}")
    lowered = text.lower()
    for word in [*_local_words(), *(extra or [])]:
        if word and word.lower() in lowered:
            raise SanitizerError("refusing to write: output contains a local user or host name")


# --- formatting ------------------------------------------------------------


def _f(value, suffix: str = "", digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}{suffix}"
    return f"{value}{suffix}"


def _pct(value) -> str:
    return "-" if value is None else f"{value:.1f}%"


def _md_text(text) -> str:
    return "_(none)_" if not text else str(text).replace("\n", " ")


_BLOCK_ROWS = (
    ("calls", "calls", str),
    ("engine-called", "engine_called", str),
    ("grounded on first try", "grounded_first_pct", _pct),
    ("grounded after retry", "grounded_after_retry_pct", _pct),
    ("template fallback", "template_pct", _pct),
    ("503 unavailable", "unavailable_503", str),
    ("uncached template (retry out of time)", "uncached_template", str),
    ("finish_reason=length", "finish_length", str),
    ("client p50 (s)", "wall_p50", _f),
    ("client p95 (s)", "wall_p95", _f),
    ("server p50 (s)", "server_p50", _f),
    ("server p95 (s)", "server_p95", _f),
    ("mean prompt tokens", "mean_prompt_tokens", _f),
    ("mean cached tokens", "mean_cached_tokens", _f),
    ("mean generated tokens", "mean_generated_tokens", _f),
)


def _summary_table(summary: dict) -> list[str]:
    modes = sorted(summary["by_mode"])
    lines = ["| metric | " + " | ".join(modes) + " | all |", "|---|" + "---|" * (len(modes) + 1)]
    for title, key, fmt in _BLOCK_ROWS:
        cells = [fmt(summary["by_mode"][m][key]) for m in modes] + [fmt(summary["all"][key])]
        lines.append(f"| {title} | " + " | ".join(cells) + " |")
    return lines


def _breakdown_tables(summary: dict) -> list[str]:
    lines: list[str] = []
    for key, groups in summary["breakdowns"].items():
        lines += ["", f"**By {key}**", "", f"| {key} | calls | first try | after retry | template | 503 |",
                  "|---|---|---|---|---|---|"]
        for name, b in groups.items():
            lines.append(
                f"| {name} | {b['calls']} | {_pct(b['grounded_first_pct'])} | "
                f"{_pct(b['grounded_after_retry_pct'])} | {_pct(b['template_pct'])} | {b['unavailable_503']} |"
            )
    return lines


def _metadata_table(meta: dict) -> list[str]:
    lines = ["| field | value |", "|---|---|"]
    for key, value in meta.items():
        lines.append(f"| {key} | {value} |")
    return lines


def _case_lines(case: dict) -> list[str]:
    board = " ".join(case["board"]) if case["board"] else "(preflop)"
    best = "best" if case["chosen_is_best"] else "not best"
    facing = "facing a bet" if case["facing_bet"] else "no bet to face"
    lines = [
        f"#### {case['case_id']} ({case['split']})",
        "",
        f"{case['street']}, board {board}, {case['position']}, {case['hand_class']}, {facing}; "
        f"chose **{case['chosen_label']}** ({best}), verdict **{case['verdict']}**",
        "",
    ]
    for mode in ("live", "review"):
        entry = case.get(mode) or {}
        note = " (texts differ across reps)" if entry.get("texts_differ") else ""
        lines.append(f"- {mode} [{entry.get('source') or 'none'}]{note}: {_md_text(entry.get('text'))}")
    lines.append("")
    return lines


def _flags_lines(flags: dict) -> list[str]:
    detail = ", ".join(f"{k} {v}" for k, v in flags["flags"].items()) or "none"
    return [f"{flags['flagged_texts']} of {flags['texts']} texts flagged ({detail})."]


def render_run(run: dict) -> str:
    lines = [f"# Coach eval run {run['label']} ({run['date']})", "", "## Run metadata", ""]
    lines += _metadata_table(run["metadata"])
    lines += ["", "## Summary", "", *_summary_table(run["summary"]), *_breakdown_tables(run["summary"])]
    s = run["summary"]
    lines += ["", f"Determinism: {s['determinism_mismatches']} of {s['determinism_pairs']} "
              "(case, mode) pairs gave different texts across reps."]
    hit = run.get("cache_hit") or {}
    if hit:
        lines += ["", "## Cache-hit pass", "", f"{hit.get('cached')} of {hit.get('calls')} calls served "
                  f"from cache; client p50 {_f(hit.get('wall_p50'))} s, p95 {_f(hit.get('wall_p95'))} s."]
    lines += ["", "## Invented-reasoning flags", "", *_flags_lines(run["flags"]), "", "## Samples", ""]
    for case in run["cases"]:
        lines += _case_lines(case)
    return "\n".join(lines).rstrip() + "\n"


def _dump(run: dict) -> str:
    return json.dumps(run, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def write_run(run: dict, results: Path = RESULTS) -> tuple[Path, Path]:
    data, md = _dump(run), render_run(run)
    sanitize(data)
    sanitize(md)
    results.mkdir(parents=True, exist_ok=True)
    stem = f"{run['date']}-{run['label']}"
    json_path, md_path = results / f"{stem}.json", results / f"{stem}.md"
    json_path.write_text(data, "utf8")
    md_path.write_text(md, "utf8")
    return json_path, md_path


def load_run(path: Path) -> dict:
    return json.loads(Path(path).read_text("utf8"))


def find_run(results: Path, label: str) -> Path:
    found = sorted(p for p in results.glob(f"????-??-??-{label}.json"))
    if not found:
        raise FileNotFoundError(f"no run labelled {label!r} in {results.name}/")
    return found[-1]


# --- before/after -----------------------------------------------------------

_COMPARE_ROWS = (
    ("grounded on first try", ("all", "grounded_first_pct"), _pct),
    ("grounded after retry", ("all", "grounded_after_retry_pct"), _pct),
    ("template fallback", ("all", "template_pct"), _pct),
    ("503 unavailable", ("all", "unavailable_503"), str),
    ("uncached template", ("all", "uncached_template"), str),
    ("finish_reason=length", ("all", "finish_length"), str),
    ("live server p50 (s)", ("live", "server_p50"), _f),
    ("live server p95 (s)", ("live", "server_p95"), _f),
    ("review server p50 (s)", ("review", "server_p50"), _f),
    ("review server p95 (s)", ("review", "server_p95"), _f),
    ("live client p95 (s)", ("live", "wall_p95"), _f),
    ("review client p95 (s)", ("review", "wall_p95"), _f),
    ("mean prompt tokens", ("all", "mean_prompt_tokens"), _f),
    ("mean generated tokens", ("all", "mean_generated_tokens"), _f),
)


def _get(run: dict, where: tuple[str, str]):
    scope, key = where
    block = run["summary"]["all"] if scope == "all" else run["summary"]["by_mode"].get(scope, {})
    return block.get(key)


def _swaps(run: dict) -> str:
    """Texts (rep 1, both modes) that claim an action other than the chosen one (#81)."""
    import swaps

    samples = [{"text": (case.get(mode) or {}).get("text"), "chosen_label": case["chosen_label"]}
               for case in run["cases"] for mode in ("live", "review")]
    result = swaps.count(samples)
    return f"{result['swapped_texts']}/{result['texts']}"


_EVAL_CASES: dict[str, dict] | None = None


def _facts_for(case_id: str):
    """The case's ``DecisionFacts`` from the committed eval set, or None."""
    global _EVAL_CASES
    import casefacts

    if _EVAL_CASES is None:
        _EVAL_CASES = {c["case_id"]: c for c in json.loads((HERE / "eval-set.json").read_text("utf8"))["cases"]}
    case = _EVAL_CASES.get(case_id)
    return None if case is None else casefacts.facts_for(case)


def _misattributions(run: dict) -> str:
    """Shown texts (rep 1, both modes) that put an option's cost on the wrong option (#83).

    Uses grounding's D11 check, so with that check in the API a shown text
    only counts if the check missed it or it is a template (never).
    """
    import casefacts  # noqa: F401  (puts the repo root on sys.path)
    from api.coach.grounding import check

    texts = flagged = 0
    for case in run["cases"]:
        facts = _facts_for(case["case_id"])
        for mode in ("live", "review"):
            text = (case.get(mode) or {}).get("text")
            if not text:
                continue
            texts += 1
            if facts is not None and check(text, facts).misattributed:
                flagged += 1
    return f"{flagged}/{texts}"


def _missing_verdicts(run: dict) -> str:
    """Texts (rep 1, both modes) with no form of the verdict word (#83)."""
    import verdicts

    samples = [{"text": (case.get(mode) or {}).get("text"), "verdict": case["verdict"],
                "chosen_is_best": case.get("chosen_is_best")}
               for case in run["cases"] for mode in ("live", "review")]
    result = verdicts.count(samples)
    return f"{result['missing_verdict']}/{result['texts']}"


_REASONS = (
    ("number not a fact", "unmatched"),
    ("verdict contradiction", "contradictions"),
    ("wrong-option cost", "misattributed"),
)


def _first_try_rejections(run: dict, key: str) -> str:
    """Calls whose first attempt the API rejected for ``key`` (from the log)."""
    samples = run.get("samples") or []
    calls = [s for s in samples if s.get("status") == 200 and not s.get("cached")]
    hit = sum(
        any(f.get("attempt") == 0 and f.get(key) for f in s.get("grounding_failures") or [])
        for s in calls
    )
    return f"{hit}/{len(calls)}"


def render_comparison(before: dict, after: dict, rubric: dict | None = None) -> str:
    b, a = before["label"], after["label"]
    lines = [f"| metric | {b} | {a} |", "|---|---|---|"]
    for title, where, fmt in _COMPARE_ROWS:
        lines.append(f"| {title} | {fmt(_get(before, where))} | {fmt(_get(after, where))} |")
    for run in (before, after):
        run.setdefault("flags", {"texts": 0, "flagged_texts": 0, "flags": {}})
    lines.append(f"| flagged texts | {before['flags']['flagged_texts']}/{before['flags']['texts']} | "
                 f"{after['flags']['flagged_texts']}/{after['flags']['texts']} |")
    lines.append(f"| action swaps (auto) | {_swaps(before)} | {_swaps(after)} |")
    lines.append(f"| verdict not stated (auto) | {_missing_verdicts(before)} | {_missing_verdicts(after)} |")
    lines.append(f"| cost misattributions shown (auto) | {_misattributions(before)} | {_misattributions(after)} |")
    for title, key in _REASONS:
        lines.append(f"| first tries rejected: {title} | {_first_try_rejections(before, key)} | "
                     f"{_first_try_rejections(after, key)} |")
    if rubric:
        for dim in ("F", "N", "C"):
            lines.append(f"| rubric {dim} | {_pct(rubric.get(b, {}).get(dim))} | {_pct(rubric.get(a, {}).get(dim))} |")
    return "\n".join(lines) + "\n"


def render_final(before: dict, after: dict, *, rubric: dict | None = None, decision: str = "",
                 notes: str = "") -> str:
    lines = [f"# Coach eval: {before['label']} vs {after['label']} ({after['date']})", ""]
    if decision:
        lines += [f"**Outcome:** {decision}", ""]
    lines += ["## Before and after", "", render_comparison(before, after, rubric).rstrip(), ""]
    if rubric:
        lines += ["Rubric: blind, scored by an independent agent. F = faithful to the facts, "
                  "N = no invented reasons, C = clear plain English at the right length.", ""]
    for run in (before, after):
        lines += [f"## Run {run['label']}", "", "### Metadata", "", *_metadata_table(run["metadata"]), "",
                  "### Summary", "", *_summary_table(run["summary"]), *_breakdown_tables(run["summary"]), "",
                  "### Flags", "", *_flags_lines(run["flags"]), ""]
    if notes:
        lines += [notes.strip(), ""]
    lines += ["## Known limits", ""] + [f"- {item}" for item in KNOWN_LIMITS] + [""]
    for run in (before, after):
        lines += [f"## Samples: {run['label']}", ""]
        for case in run["cases"]:
            lines += _case_lines(case)
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the before/after coach eval report.")
    parser.add_argument("--before", default="v1")
    parser.add_argument("--after", default="v2")
    parser.add_argument("--rubric", type=Path, help="rubric summary JSON from rubric.py import")
    parser.add_argument("--decision", default="")
    parser.add_argument("--notes", type=Path, help="markdown file with extra sections (tuning, wide check)")
    parser.add_argument("--date", default=date_cls.today().isoformat())
    parser.add_argument("--name", help="file name under results/ without .md (default: the date)")
    args = parser.parse_args(argv)
    before = load_run(find_run(RESULTS, args.before))
    after = load_run(find_run(RESULTS, args.after))
    rubric = json.loads(args.rubric.read_text("utf8")) if args.rubric else None
    notes = args.notes.read_text("utf8") if args.notes else ""
    md = render_final(before, after, rubric=rubric, decision=args.decision, notes=notes)
    sanitize(md)
    out = RESULTS / f"{args.name or args.date}.md"
    out.write_text(md, "utf8")
    print(f"wrote results/{out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
