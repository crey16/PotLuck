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
    assert swaps.kind_of("R25") == "raise"  # raw legacy code (#83)


def test_count_over_samples_skips_empty_texts():
    samples = [
        {"text": "You checked.", "chosen_label": "Bet to 3.6bb"},
        {"text": "You bet to 3.6bb.", "chosen_label": "Bet to 3.6bb"},
        {"text": None, "chosen_label": "Check"},
    ]
    assert swaps.count(samples) == {"texts": 2, "swapped_texts": 1, "unclassified": 0}


# --------------------------------------------------------------------------
# #83 (N2): wider claim forms, and labels whose first word is not an action
# --------------------------------------------------------------------------


@pytest.mark.parametrize("text, label, expected", [
    # "your <action>"
    ("Your check was a blunder.", "Bet 6bb", ["check"]),
    ("Your bet of 6bb was a blunder.", "Bet 6bb", []),
    ("Your fold here was correct.", "Call", ["fold"]),
    ("Your raise to 4.5bb was the best option.", "Raise to 4.5bb", []),
    ("Your all-in was a blunder.", "Call", ["all_in"]),
    # "you've <past>", curly apostrophe too
    ("You've checked, which was a blunder.", "Bet 6bb", ["check"]),
    ("You\u2019ve called, which was correct.", "Fold", ["call"]),
    ("You've bet 6bb, a blunder.", "Bet 6bb", []),
    # present tense "you check"
    ("You check here, which is a blunder.", "Bet 6bb", ["check"]),
    ("You call the 3bb bet, an inaccuracy.", "Call", []),
    ("You raise to 4.5bb.", "Check", ["raise"]),
    # ... but a condition is not a claim
    ("If you check, the solver loses 1bb.", "Bet 6bb", []),
    ("When you fold here you lose the pot.", "Call", []),
    # ... nor is an object of make/let/force
    ("Call is the only option that doesn't make you fold.", "Raise to 21bb", []),
    ("It lets you check behind.", "Bet 6bb", []),
    # third person
    ("The player checked, which was a blunder.", "Bet 6bb", ["check"]),
    ("The player bet 6bb, a blunder.", "Bet 6bb", []),
    ("The player has folded.", "Call", ["fold"]),
    # gerund subject with a verdict about the player's play
    ("Checking was a blunder here.", "Bet 6bb", ["check"]),
    ("Folding here was an inaccuracy.", "Call", ["fold"]),
    ("Calling was a mistake.", "Fold", ["call"]),
    # Praise of another action may be about the best option, so it is not counted.
    ("Calling was correct, as the solver's best option.", "Fold", []),
    ("Betting 6bb was a blunder.", "Bet 6bb", []),
    # ... but naming the best option, or a counterfactual, is not a claim
    ("Checking was the solver's best option.", "Bet 6bb", []),
    ("Checking was the best option.", "Bet 6bb", []),
    ("Checking would have been correct.", "Bet 6bb", []),
    ("Folding would cost 2.07bb more than Raise to 2.5bb.", "Raise to 2.5bb", []),
])
def test_wider_claim_forms(text, label, expected):
    assert swaps.swapped(text, label) == expected


@pytest.mark.parametrize("label, kind", [
    ("Raise to 15bb", "raise"),
    ("Min-raise to 2bb", "raise"),
    ("Shove", "all_in"),
    ("Jam 83.4bb", "all_in"),
    ("All-in 83.4bb", "all_in"),
    ("Go all in", "all_in"),
    ("Open to 2.5bb", None),
    ("R25", "raise"),
    ("B33", "bet"),
    ("X", "check"),
    ("F", "fold"),
    ("C", "call"),
    ("A830", "all_in"),
    ("", None),
])
def test_kind_of_reads_any_action_word_or_raw_code(label, kind):
    assert swaps.kind_of(label) == kind


def test_a_label_with_no_known_action_is_counted_not_silently_passed():
    samples = [
        {"text": "You checked.", "chosen_label": "Open to 2.5bb"},
        {"text": "You checked.", "chosen_label": "Bet 6bb"},
    ]
    assert swaps.count(samples) == {"texts": 2, "swapped_texts": 1, "unclassified": 1}


def test_count_reports_zero_unclassified_when_every_label_is_known():
    samples = [{"text": "You bet 6bb.", "chosen_label": "Bet 6bb"}]
    assert swaps.count(samples) == {"texts": 1, "swapped_texts": 0, "unclassified": 0}
