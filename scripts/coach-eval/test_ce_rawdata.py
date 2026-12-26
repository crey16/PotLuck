import json

import pytest

import rawdata
import report


def _run(label):
    cases = []
    for n, case_id in enumerate(("flop-01", "river-02")):
        cases.append({
            "case_id": case_id, "split": "tune", "street": "flop", "chosen_label": "Check",
            "verdict": "correct", "chosen_is_best": True,
            "live": {"text": f"{label} live {n}.", "source": "llm"},
            "review": {"text": f"{label} review {n}.", "source": "llm"},
        })
    return {"label": label, "cases": cases}


KEY = {
    "R001": {"label": "v3", "case_id": "flop-01", "split": "tune", "mode": "live"},
    "R002": {"label": "v4", "case_id": "flop-01", "split": "tune", "mode": "live"},
    "R003": {"label": "v3", "case_id": "river-02", "split": "tune", "mode": "review"},
    "R004": {"label": "v4", "case_id": "river-02", "split": "tune", "mode": "review"},
}
SCORES = {
    "R001": {"F": 0, "N": 1, "C": 1},
    "R002": {"F": 1, "N": 1, "C": 1},
    "R003": {"F": 1, "N": 0, "C": 0},
    "R004": {"F": 1, "N": 1, "C": 0},
}


def test_rubric_raw_joins_key_scores_and_texts():
    raw = rawdata.rubric_raw(KEY, SCORES, [_run("v3"), _run("v4")], issue="#83")
    assert raw["format"] == rawdata.RUBRIC_FORMAT
    assert raw["issue"] == "#83"
    first = raw["items"][0]
    assert first == {"item": "R001", "label": "v3", "case_id": "flop-01", "split": "tune", "mode": "live",
                     "F": 0, "N": 1, "C": 1, "text": "v3 live 0."}
    assert [i["item"] for i in raw["items"]] == ["R001", "R002", "R003", "R004"]


def test_rubric_raw_refuses_partial_scores():
    with pytest.raises(ValueError):
        rawdata.rubric_raw(KEY, {"R001": SCORES["R001"]}, [_run("v3"), _run("v4")], issue="#83")


def test_recompute_rubric_matches_rubric_import():
    raw = rawdata.rubric_raw(KEY, SCORES, [_run("v3"), _run("v4")], issue="#83")
    import rubric

    assert rawdata.recompute_rubric(raw) == rubric.import_scores(SCORES, KEY)
    assert rawdata.recompute_rubric(raw)["v4"]["F"] == 100.0


def _diag():
    def attempt(ok, text, **extra):
        a = {"attempt": 0, "seed": 0, "raw": " " + text, "text": text, "ok": ok, "unmatched": [],
             "contradictions": [], "misattributed": [], "empty": False, "finish_reason": "end_of_text",
             "prompt_tokens": 400, "cached_tokens": 300, "generated_tokens": 20, "wall_s": 1.0}
        a.update(extra)
        return a

    return {
        "label": "v4", "prompt_version": "coach-prompt:v4",
        "cases": [
            {"case_id": "wide-001", "split": "wide", "street": "flop", "board": ["6s", "5d", "4h"],
             "position": "BB", "hand_class": "one_pair", "chosen_label": "Bet to 3.6bb", "verdict": "blunder",
             "chosen_is_best": False, "facing_bet": False, "facts_text": "Decision facts\n...",
             "live": {"source": "llm", "text": "You checked, a blunder.", "texts_differ": False,
                      "attempts": [attempt(True, "You checked, a blunder.")]},
             "review": {"source": "template", "text": "Template.", "texts_differ": False,
                        "attempts": [attempt(False, "It was a mistake.", contradictions=["mistake"]),
                                     attempt(False, "Costs 9bb.", unmatched=["9bb"], finish_reason="length")]}},
        ],
    }


def test_wide_raw_keeps_texts_and_reasons_but_not_the_prompt_or_timings():
    raw = rawdata.wide_raw(_diag(), seed=83, issue="#83")
    assert raw["format"] == rawdata.WIDE_FORMAT
    assert raw["seed"] == 83 and raw["label"] == "v4"
    case = raw["cases"][0]
    assert "facts_text" not in case
    review = case["review"]
    assert review["source"] == "template"
    assert review["attempts"][0] == {"ok": False, "text": "It was a mistake.", "unmatched": [],
                                     "contradictions": ["mistake"], "misattributed": [], "empty": False,
                                     "finish_reason": "end_of_text", "generated_tokens": 20}
    report.sanitize(json.dumps(raw))


def test_recompute_wide_counts_grounding_templates_and_swaps():
    raw = rawdata.wide_raw(_diag(), seed=83, issue="#83")
    out = rawdata.recompute_wide(raw)
    assert out["calls"] == 2
    assert out["grounded_first"] == 1 and out["grounded_after_retry"] == 1
    assert out["template"] == 1
    assert out["length_capped"] == 1
    # Swaps and flags are counted on shown model texts only, with today's counters.
    assert out["swaps"] == {"texts": 1, "swapped_texts": 1, "unclassified": 0}
    assert out["first_try_rejections"]["contradictions"] == 1


def test_write_raw_sanitizes(tmp_path):
    bad = {"format": rawdata.WIDE_FORMAT, "note": "/Users/someone/x"}
    with pytest.raises(report.SanitizerError):
        rawdata.write_raw(bad, tmp_path / "x.json")
    assert not (tmp_path / "x.json").exists()


def test_committed_raw_files_recompute_their_recorded_numbers():
    files = sorted(rawdata.RAW.glob("*.json"))
    assert files, "results/raw/ holds the committed raw data"
    for path in files:
        raw = json.loads(path.read_text("utf8"))
        if raw["format"] == rawdata.RUBRIC_FORMAT:
            assert rawdata.recompute_rubric(raw) == raw["recorded"], path.name
        else:
            got = rawdata.recompute_wide(raw)
            for key, value in raw["recorded"].items():
                assert got[key] == value, (path.name, key)


def test_recompute_wide_counts_missing_verdicts_on_shown_texts():
    out = rawdata.recompute_wide(rawdata.wide_raw(_diag(), seed=83, issue="#83"))
    assert out["verdicts"] == {"texts": 1, "missing_verdict": 0}
