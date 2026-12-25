import pytest

import metrics


def s(case="c1", mode="live", rep=1, status=200, source="llm", attempts=1, text="Fold.",
      wall=1.0, elapsed=0.9, street="flop", verdict="correct", split="tune",
      finish="end_of_text", prompt=300, cached_t=180, gen=20):
    return {"case_id": case, "mode": mode, "rep": rep, "status": status, "source": source,
            "attempts": attempts, "text": text, "wall_s": wall, "elapsed_s": elapsed,
            "street": street, "verdict": verdict, "split": split, "finish_reason": finish,
            "prompt_tokens": prompt, "cached_tokens": cached_t, "generated_tokens": gen,
            "cached": False}


@pytest.mark.parametrize("values,p,expected", [
    ([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 50, 5),
    ([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95, 10),
    ([3, 1, 2], 50, 2),
    ([5], 95, 5),
    (list(range(1, 101)), 95, 95),
    (list(range(1, 21)), 95, 19),
])
def test_nearest_rank(values, p, expected):
    assert metrics.nearest_rank(values, p) == expected


def test_nearest_rank_empty_is_none():
    assert metrics.nearest_rank([], 50) is None


def test_denominators_and_separate_counts():
    samples = [
        s(case="a", source="llm"),
        s(case="b", source="llm_retry", attempts=2),
        s(case="c", source="template", attempts=2),
        s(case="d", source="template", attempts=1),          # retry ran out: uncached template
        s(case="e", status=503, source=None, attempts=None, text=None, elapsed=None),
        s(case="f", source="template", attempts=0),          # template without the engine
        s(case="g", source="llm", finish="length"),
    ]
    block = metrics.summarize(samples)["all"]
    assert block["calls"] == 7
    assert block["engine_called"] == 5          # a b c d g
    assert block["llm"] == 2 and block["llm_retry"] == 1 and block["template"] == 2
    assert block["grounded_first_pct"] == pytest.approx(40.0)
    assert block["grounded_after_retry_pct"] == pytest.approx(60.0)
    assert block["template_pct"] == pytest.approx(40.0)
    assert block["unavailable_503"] == 1
    assert block["uncached_template"] == 1
    assert block["template_without_engine"] == 1
    assert block["finish_length"] == 1


def test_latency_per_mode_and_tokens():
    samples = [s(mode="live", wall=w, elapsed=w - 0.1) for w in (1.0, 2.0, 3.0, 4.0)]
    samples += [s(mode="review", wall=5.0, elapsed=4.5, prompt=400, cached_t=0, gen=60)]
    out = metrics.summarize(samples)
    live = out["by_mode"]["live"]
    assert live["wall_p50"] == 2.0 and live["wall_p95"] == 4.0
    assert live["server_p50"] == pytest.approx(1.9)
    assert out["by_mode"]["review"]["mean_generated_tokens"] == 60
    assert out["all"]["mean_prompt_tokens"] == pytest.approx((300 * 4 + 400) / 5)


def test_breakdowns():
    samples = [s(street="flop", verdict="blunder", split="holdout", source="template", attempts=2),
               s(street="flop", verdict="correct"), s(street="river", verdict="correct")]
    out = metrics.summarize(samples)["breakdowns"]
    assert out["street"]["flop"]["engine_called"] == 2
    assert out["street"]["flop"]["grounded_first_pct"] == pytest.approx(50.0)
    assert out["verdict"]["blunder"]["template"] == 1
    assert out["split"]["holdout"]["calls"] == 1


def test_determinism_mismatches():
    samples = [s(case="a", rep=1, text="X."), s(case="a", rep=2, text="X."),
               s(case="b", rep=1, text="Y."), s(case="b", rep=2, text="Z."),
               s(case="b", mode="review", rep=1, text="Q."), s(case="b", mode="review", rep=2, text="Q.")]
    out = metrics.summarize(samples)
    assert out["determinism_pairs"] == 3
    assert out["determinism_mismatches"] == 1
