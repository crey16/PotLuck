import pytest

import verdicts


@pytest.mark.parametrize("text, verdict, missing, best", [
    ("You called, which was correct.", "correct", False, False),
    ("You correctly called.", "correct", False, False),
    ("You called, the solver's best option.", "correct", True, False),
    # A best action's "best option" states a correct verdict.
    ("You called, the solver's best option.", "correct", False, True),
    ("You called.", "correct", True, True),
    ("You folded, which is acceptable.", "acceptable", False, False),
    ("You bet 6bb, an inaccuracy.", "inaccuracy", False, False),
    ("You bet 6bb; this was inaccurate.", "inaccuracy", False, False),
    ("You called, a blunder.", "blunder", False, False),
    ("You called, but the solver's best option was Fold.", "blunder", True, False),
    ("You called.", "ungraded", False, False),  # nothing to state
    ("", "blunder", False, False),
])
def test_missing_verdict(text, verdict, missing, best):
    assert verdicts.missing(text, verdict, chosen_is_best=best) is missing


def test_count_over_samples():
    samples = [
        {"text": "You called, a blunder.", "verdict": "blunder"},
        {"text": "You called.", "verdict": "blunder"},
        {"text": None, "verdict": "blunder"},
    ]
    assert verdicts.count(samples) == {"texts": 2, "missing_verdict": 1}
