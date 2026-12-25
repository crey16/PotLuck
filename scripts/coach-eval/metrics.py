"""Eval metrics (Plan D8), pure functions over sample records.

A sample is one ``POST /api/coach/explain`` call joined to its log line:
``status``, ``source``, ``attempts`` (engine replies received), ``text``,
``wall_s`` (client), ``elapsed_s`` (server), token counts, ``finish_reason``
and the case's ``street``/``verdict``/``split``.

Denominator for the grounding rates: **engine-called** calls, i.e. answered
(200) calls minus the template the service serves without calling the
engine (``source=template, attempts=0``; ungraded decisions). Counted
separately, never folded into "template": 503s (``unavailable_503``) and
templates served because the retry failed or ran out of time
(``uncached_template``: ``source=template, attempts=1``; the service does
not store those). Latency percentiles are nearest-rank.
"""
from __future__ import annotations

import math
from collections import defaultdict
from statistics import fmean


def nearest_rank(values, p: float):
    data = sorted(v for v in values if v is not None)
    if not data:
        return None
    rank = max(1, math.ceil(p * len(data) / 100))
    return data[rank - 1]


def _pct(part: int, whole: int):
    return None if whole == 0 else round(100.0 * part / whole, 1)


def _mean(values):
    data = [v for v in values if v is not None]
    return None if not data else round(fmean(data), 1)


def _engine_called(sample: dict) -> bool:
    if sample["status"] != 200:
        return False
    return not (sample["source"] == "template" and (sample.get("attempts") or 0) == 0)


def block(samples: list[dict]) -> dict:
    called = [x for x in samples if _engine_called(x)]
    llm = sum(x["source"] == "llm" for x in called)
    retry = sum(x["source"] == "llm_retry" for x in called)
    template = sum(x["source"] == "template" for x in called)
    return {
        "calls": len(samples),
        "engine_called": len(called),
        "llm": llm,
        "llm_retry": retry,
        "template": template,
        "grounded_first_pct": _pct(llm, len(called)),
        "grounded_after_retry_pct": _pct(llm + retry, len(called)),
        "template_pct": _pct(template, len(called)),
        "unavailable_503": sum(x["status"] == 503 for x in samples),
        "other_errors": sum(x["status"] not in (200, 503) for x in samples),
        "uncached_template": sum(
            x["status"] == 200 and x["source"] == "template" and x.get("attempts") == 1
            for x in samples
        ),
        "template_without_engine": sum(
            x["status"] == 200 and x["source"] == "template" and (x.get("attempts") or 0) == 0
            for x in samples
        ),
        "finish_length": sum(x.get("finish_reason") == "length" for x in samples),
        "wall_p50": nearest_rank([x.get("wall_s") for x in samples], 50),
        "wall_p95": nearest_rank([x.get("wall_s") for x in samples], 95),
        "server_p50": nearest_rank([x.get("elapsed_s") for x in samples], 50),
        "server_p95": nearest_rank([x.get("elapsed_s") for x in samples], 95),
        "mean_prompt_tokens": _mean(x.get("prompt_tokens") for x in called),
        "mean_cached_tokens": _mean(x.get("cached_tokens") for x in called),
        "mean_generated_tokens": _mean(x.get("generated_tokens") for x in called),
    }


def _group(samples: list[dict], key: str) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for x in samples:
        groups[str(x[key])].append(x)
    return {k: block(v) for k, v in sorted(groups.items())}


def determinism(samples: list[dict]) -> tuple[int, int]:
    """(pairs, mismatches): (case, mode) pairs whose texts differ across reps."""
    texts: dict[tuple, set] = defaultdict(set)
    for x in samples:
        if x["status"] == 200:
            texts[(x["case_id"], x["mode"])].add(x["text"])
    return len(texts), sum(len(v) > 1 for v in texts.values())


def summarize(samples: list[dict]) -> dict:
    pairs, mismatches = determinism(samples)
    return {
        "all": block(samples),
        "by_mode": _group(samples, "mode"),
        "breakdowns": {key: _group(samples, key) for key in ("street", "verdict", "split")},
        "determinism_pairs": pairs,
        "determinism_mismatches": mismatches,
    }
