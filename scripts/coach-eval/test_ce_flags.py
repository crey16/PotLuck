import pytest

import flags

POSITIVE = [
    ("other_players", "Wait and see what the other players do."),
    ("other_players", "Your opponents will fold often."),
    ("table", "This uses the table dynamics well."),
    ("table", "Your table image matters here."),
    ("table", "Take advantage of the table's aggression."),
    ("table", "Nobody at the table has shown strength."),
    ("pot_odds", "You are getting the right pot odds to call."),
    ("implied_odds", "The implied odds make this a call."),
    ("bluff", "Try and bluff the river."),
    ("bluff", "This is a good bluffing spot."),
    ("gto", "GTO says check here."),
    ("reads", "Without reads, checking is fine."),
    ("reads", "If you have a read on them, bet."),
    ("always", "You should always fold this hand."),
    # #83 N1: equity belongs to the hand, never to one option.
    ("equity_by_option", "The equity of calling is 25.5%, which is lower than folding."),
    ("equity_by_option", "The equity of Check is 98.4%."),
    ("equity_by_option", "Your equity of 45.5% is higher than the 33.3% equity of betting."),
    ("equity_by_option", "Folding is the best option with 31.4% equity."),
    ("equity_by_option", "Call and Raise both have a 62.4% equity chance."),
]

NEGATIVE = [
    ("table", "Checking keeps the pot small."),
    ("table", "The board is a stable texture."),
    ("other_players", "Your opponent has a strong range."),
    ("pot_odds", "The pot is 6bb and you call 2bb."),
    ("bluff", "Your blue chip stack is fine."),
    ("gto", "You got top pair."),
    ("reads", "It reads as a strong line on the board."),
    ("always", "The solver mostly bets here."),
    ("equity_by_option", "Your equity was 26.7%, and it cost 1.15bb to call."),
    ("equity_by_option", "You called with 54.1% equity, which was correct."),
    ("equity_by_option", "You raised to 4.5bb, and your equity is 45.9%."),
]


@pytest.mark.parametrize("name,text", POSITIVE)
def test_positive(name, text):
    assert name in flags.flag(text)


@pytest.mark.parametrize("name,text", NEGATIVE)
def test_negative(name, text):
    assert name not in flags.flag(text)


def test_should_only_on_a_right_decision():
    text = "You should bet to 6bb because it's the solver's best option."
    assert "should_on_right" in flags.flag(text, verdict="correct")
    assert "should_on_right" in flags.flag(text, verdict="acceptable")
    assert "should_on_right" in flags.flag(text, verdict="inaccuracy", chosen_is_best=True)
    assert "should_on_right" not in flags.flag(text, verdict="blunder")
    assert "should_on_right" not in flags.flag("A fold costs 1.2bb.", verdict="correct")


def test_bluff_catcher_is_still_bluff_talk():
    # Bluff vocabulary is invented reasoning whatever the compound.
    assert "bluff" in flags.flag("Your hand is a bluff catcher.")


def test_count_texts_ignores_none_and_counts_per_text():
    samples = [
        {"text": "GTO says bluff.", "verdict": "blunder", "chosen_is_best": False},
        {"text": None, "verdict": "correct", "chosen_is_best": True},
        {"text": "Fine.", "verdict": "correct", "chosen_is_best": True},
    ]
    out = flags.count(samples)
    assert out["texts"] == 2
    assert out["flagged_texts"] == 1
    assert out["flags"] == {"bluff": 1, "gto": 1}
