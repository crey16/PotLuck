import pytest

import verdicts


@pytest.mark.parametrize("text, verdict, missing", [
    ("You called, which was correct.", "correct", False),
    ("You correctly called.", "correct", False),
    ("You called, the solver's best option.", "correct", True),
    ("You folded, which is acceptable.", "acceptable", False),
    ("You bet 6bb, an inaccuracy.", "inaccuracy", False),
    ("You bet 6bb; this was inaccurate.", "inaccuracy", False),
    ("You called, a blunder.", "blunder", False),
    ("You called, but the solver's best option was Fold.", "blunder", True),
    ("You called.", "ungraded", False),  # nothing to state
    ("", "blunder", False),
])
def test_missing_verdict(text, verdict, missing):
    assert verdicts.missing(text, verdict) is missing


def test_count_over_samples():
    samples = [
        {"text": "You called, a blunder.", "verdict": "blunder"},
        {"text": "You called.", "verdict": "blunder"},
        {"text": None, "verdict": "blunder"},
    ]
    assert verdicts.count(samples) == {"texts": 2, "missing_verdict": 1}
