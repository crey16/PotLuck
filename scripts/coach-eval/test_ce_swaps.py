import pytest

import swaps


@pytest.mark.parametrize("text, label, expected", [
    ("You checked the board, and the solver's best option was Check.", "Bet to 3.6bb", ["check"]),
    ("You bet to 3.6bb, which is a blunder.", "Bet to 3.6bb", []),
    ("You bet 6bb on the river.", "Bet to 6bb", []),
    ("You folded, which is correct.", "Fold", []),
    ("You chose to fold, which is a blunder.", "Call", ["fold"]),
    ("You raised to 2.5bb, the best option.", "Raise to 2.5bb", []),
    ("You called the turn. The best option was Fold, not Call.", "Call", []),
    ("You went all in, which is a blunder.", "All In", []),
    ("You went all-in.", "Fold", ["all_in"]),
    ("You have checked.", "Bet to 6bb", ["check"]),
    # Talking about the best option is not a claim about the player's action.
    ("You bet to 3.6bb, but you could have checked instead.", "Bet to 3.6bb", []),
    ("Checking was the solver's best option.", "Bet to 3.6bb", []),
    ("", "Check", []),
])
def test_claimed_actions_that_differ_from_the_chosen_one(text, label, expected):
    assert swaps.swapped(text, label) == expected


def test_kind_of_label():
    assert swaps.kind_of("Raise to 15bb") == "raise"
    assert swaps.kind_of("All In") == "all_in"
    assert swaps.kind_of("Check") == "check"
    assert swaps.kind_of("R25") is None


def test_count_over_samples_skips_empty_texts():
    samples = [
        {"text": "You checked.", "chosen_label": "Bet to 3.6bb"},
        {"text": "You bet to 3.6bb.", "chosen_label": "Bet to 3.6bb"},
        {"text": None, "chosen_label": "Check"},
    ]
    assert swaps.count(samples) == {"texts": 2, "swapped_texts": 1}
