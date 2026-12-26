"""Tests for coach number grounding and the template fallback (issue #56).

Fixtures are built directly as ``DecisionFacts`` (no rows), with values
already rounded the way ``api/coach/facts.py`` stores them. The 62-case
table in ``CASES`` is the one in the #56 Plan, plus case 47b (see below).
"""

from __future__ import annotations

import dataclasses
import logging
import random
import re
from decimal import Decimal

import pytest

from api.coach.facts import (
    ActionFact,
    DecisionFacts,
    format_number,
    round_bb1,
    round_bb2,
    round_pct,
)
from api.coach.grounding import (
    MAX_SENTENCES,
    TEMPLATE_SENTENCES,
    GroundingResult,
    Number,
    _fact_sets,
    _mask,
    check,
    clean,
    extract_numbers,
    ground,
    template_explanation,
)

# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


def _act(label, kind, amount=None, freq=None, loss=None, chosen=False, best=False):
    return ActionFact(
        label=label,
        kind=kind,
        amount_bb=amount,
        freq_pct=freq,
        ev_loss_bb=loss,
        is_chosen=chosen,
        is_best=best,
    )


def _facts(**overrides) -> DecisionFacts:
    base = dict(
        decision_id="d-1",
        street="flop",
        board=("Kd", "7h", "2s"),
        hand_class="one_pair",
        board_texture="unpaired_rainbow_disconnected",
        position="BB",
        pot_bb=7.3,
        to_call_bb=1.8,
        equity_pct=54.0,
        ev_tolerance_bb=None,
        verdict="correct",
        grading_source="solver",
        alternatives_complete=True,
        actions=(),
    )
    base.update(overrides)
    return DecisionFacts(**base)


# A: solver flop Kd7h2s, BB facing 1.8bb, chose Call (tied best with Raise).
A = _facts(
    actions=(
        _act("Fold", "fold", None, 0.0, 2.0),
        _act("Call", "call", None, 58.0, 0.0, chosen=True, best=True),
        _act("Raise to 4.5bb", "raise", 4.5, 42.0, 0.0, best=True),
    ),
)

# Ab: A with Fold chosen, graded a blunder.
Ab = _facts(
    verdict="blunder",
    actions=(
        _act("Fold", "fold", None, 0.0, 2.0, chosen=True),
        _act("Call", "call", None, 58.0, 0.0, best=True),
        _act("Raise to 4.5bb", "raise", 4.5, 42.0, 0.0, best=True),
    ),
)

# R: river, acceptable fold (synthetic).
R = _facts(
    street="river",
    board=("Kd", "7h", "2s", "8d", "6d"),
    board_texture="unpaired_monotone_disconnected",
    pot_bb=12.4,
    to_call_bb=4.1,
    equity_pct=38.0,
    verdict="acceptable",
    actions=(
        _act("Fold", "fold", None, 45.0, 0.15, chosen=True),
        _act("Call", "call", None, 55.0, 0.0, best=True),
    ),
)

# P: preflop BTN 33 Fold, loss 0.37 > SE 0.31, graded correct.
P = _facts(
    street="preflop",
    board=(),
    hand_class="33",
    board_texture="preflop",
    position="BTN",
    pot_bb=None,
    to_call_bb=None,
    equity_pct=None,
    ev_tolerance_bb=0.31,
    actions=(
        _act("Raise to 2.5bb", "raise", 2.5, None, 0.0, best=True),
        _act("Fold", "fold", None, None, 0.37, chosen=True),
    ),
)

# P2: preflop BTN 32o Fold, loss 0.05 <= SE 0.48.
P2 = dataclasses.replace(
    P,
    hand_class="32o",
    ev_tolerance_bb=0.48,
    actions=(
        _act("Raise to 2.5bb", "raise", 2.5, None, 0.0, best=True),
        _act("Fold", "fold", None, None, 0.05, chosen=True),
    ),
)

# L: legacy postflop. Stored as solver/ungraded; one raw-code action, EV
# facts suppressed (stored freq 0.31 / loss 0.35 never reach the facts).
L = _facts(
    hand_class=None,
    board_texture=None,
    pot_bb=None,
    to_call_bb=None,
    equity_pct=None,
    verdict="ungraded",
    alternatives_complete=False,
    actions=(_act("B33", "bet", 3.3, None, None, chosen=True),),
)

# B: legacy preflop, reference/ungraded, AKs raise with no amount.
B = _facts(
    street="preflop",
    board=(),
    hand_class="AKs",
    board_texture=None,
    position="BTN",
    pot_bb=None,
    to_call_bb=None,
    equity_pct=None,
    verdict="ungraded",
    grading_source="reference",
    alternatives_complete=False,
    actions=(_act("R25", "raise", None, None, None, chosen=True),),
)

# A1: A with equity 54.1% (one-decimal percentages, precision amendment).
A1 = dataclasses.replace(A, equity_pct=54.1)

# C_ZERO: nothing to call (to-call 0 renders as "nothing", not a number).
C_ZERO = dataclasses.replace(
    A,
    to_call_bb=0.0,
    actions=(
        _act("Check", "check", None, 60.0, 0.0, chosen=True, best=True),
        _act("Bet to 2.5bb", "bet", 2.5, 40.0, 0.1),
    ),
)

FIXTURES = {
    "A": A,
    "Ab": Ab,
    "R": R,
    "P": P,
    "P2": P2,
    "L": L,
    "B": B,
    "A1": A1,
    "C_ZERO": C_ZERO,
}


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_typed_fact_sets_cover_numbers_exactly(name):
    facts = FIXTURES[name]
    pct, bb = _fact_sets(facts)
    assert pct | bb == {Decimal(repr(n)) for n in facts.numbers()}


# --------------------------------------------------------------------------
# The 62-case table
# --------------------------------------------------------------------------

OK = True
NO = False

# (id, fixture, text, ok, unmatched, contradictions)
CASES = [
    (
        1,
        A,
        "Call was one of the solver's best options here, with 54% equity.",
        OK,
        [],
        [],
    ),
    (2, A, "Calling 1.8bb into a 7.3bb pot is fine.", OK, [], []),
    (3, A, "The solver calls 58% and raises to 4.5bb 42% of the time.", OK, [], []),
    (4, A, "You have 55% equity.", NO, ["55%"], []),
    (5, A, "Folding would cost 2bb.", OK, [], []),
    (6, A, "Folding would cost 2.00 big blinds.", OK, [], []),
    (7, A, "Folding would cost two big blinds.", OK, [], []),
    (8, A, "Folding would cost three big blinds.", NO, ["three big blinds"], []),
    (9, A, "Your equity is 0.54 here.", OK, [], []),
    (10, A, "Your equity is 0.54bb.", NO, ["0.54bb"], []),
    (11, A, "Equity of 54.0% is enough.", OK, [], []),
    (12, A, "Equity of 54.1% is enough.", NO, ["54.1%"], []),
    (13, A, "The solver calls fifty-eight percent of the time.", OK, [], []),
    (14, A, "The solver calls between 42-58% of the time.", OK, [], []),
    (15, A, "The solver calls 40\u201350% of the time.", NO, ["40", "50%"], []),
    (16, A, "between 42 and 58 percent", OK, [], []),
    (17, A, "The solver calls about half the time.", NO, ["half the time"], []),
    (18, A, "A half pot bet would be worse.", NO, ["half pot"], []),
    (19, A, "A 3/4 pot raise would be worse.", NO, ["3/4 pot"], []),
    (20, A, "A two-thirds pot bet is standard.", NO, ["two-thirds pot"], []),
    (21, A, "Raise to 4.50bb is also best.", OK, [], []),
    (22, A, "Raise to 5bb is also best.", NO, ["5bb"], []),
    (23, A, "On Kd 7h 2s you have one pair.", OK, [], []),
    (24, A, "On Kd7h2s you should call.", OK, [], []),
    (25, A, "The 7\u2665 and 2\u2660 don't help you.", OK, [], []),
    (26, A, "The 9 of spades or the nine of hearts would change this.", OK, [], []),
    (27, A, "T9s and AKo would also call here.", OK, [], []),
    (28, A, "With 33 you would call too.", NO, ["33"], []),
    (29, P, "With 33 on the button, folding is close.", OK, [], []),
    (30, P, "Pocket 33s are close to a fold.", OK, [], []),
    (31, P, "The solver folds 33% of the time.", NO, ["33%"], []),
    (32, A, "Against a 3-bet or a 4bet you would fold.", OK, [], []),
    (33, A, "Two pair or 3 of a kind would raise.", OK, [], []),
    (34, A, "Your 1st choice, Option 2, is a call.", OK, [], []),
    (35, A, "1. Call is the best option here.", OK, [], []),
    (36, A, "There are 2 options that tie.", OK, [], []),
    (37, A, "You have 9 outs to improve.", NO, ["9"], []),
    (38, A, "In 2024 the solver would still call.", NO, ["2024"], []),
    (39, A, "Over 1,000 hands this adds up.", NO, ["1,000"], []),
    (40, A, "Calling 1.8bb leaves 5.5bb for the rest.", NO, ["5.5bb"], []),
    (41, A, "You get pot odds of 20%.", NO, ["20%"], []),
    (42, A, "Calling has EV +2.5bb.", NO, ["+2.5bb"], []),
    (43, A, "B33 was an option.", NO, ["33"], []),
    (44, R, "Fold costs \u22120.15bb against the best option.", OK, [], []),
    (45, R, "Fold costs 0.15bb, and the solver folds 45% here.", OK, [], []),
    (46, R, "Fold costs about 0.2bb.", NO, ["0.2bb"], []),
    (47, R, "Fold costs 0bb.", NO, ["0bb"], []),
    (48, R, "Folding is not a mistake here.", OK, [], []),
    (49, R, "Folding is a small mistake here.", NO, [], ["mistake"]),
    (
        50,
        P,
        "Folding costs 0.37bb, inside the solver's margin of error of 0.31bb.",
        OK,
        [],
        [],
    ),
    (51, P, "Folding costs about 0.4bb.", NO, ["0.4bb"], []),
    # Preflop frequencies are never shown (pure 0/100 best response), so
    # they are not facts (precision amendment on #52; the plan predates it).
    (52, P, "Raising is 100% here.", NO, ["100%"], []),
    (53, Ab, "Folding is a blunder; Call was the best option.", OK, [], []),
    (54, Ab, "Your fold was correct here.", NO, [], ["Your fold was correct"]),
    (55, A, "Calling is wrong here.", NO, [], ["wrong"]),
    (56, L, "Your bet of 3.3bb was not graded.", OK, [], []),
    (57, L, "Your bet costs 0.35bb.", NO, ["0.35bb"], []),
    (58, L, "The solver bets 31% here.", NO, ["31%"], []),
    (59, B, "Raising AKs is a standard open.", OK, [], []),
    (60, B, "Raising AKs is a mistake.", NO, [], ["mistake"]),
    (62, A, "The BB should call 1.8bb.", OK, [], []),
    # Precision amendment: a best option's 0 loss reads "best" in the prompt,
    # so it is not a number fact; percentages carry one decimal.
    (63, A, "Calling costs 0bb here.", NO, ["0bb"], []),
    (64, A1, "You have 54.1% equity.", OK, [], []),
    (65, A1, "You have 54% equity.", NO, ["54%"], []),
    (66, A1, "Your equity is 0.541 here.", OK, [], []),
    (67, C_ZERO, "You had 0bb to call.", NO, ["0bb"], []),
]


@pytest.mark.parametrize(
    "facts,text,ok,unmatched,contradictions",
    [case[1:] for case in CASES],
    ids=[str(case[0]) for case in CASES],
)
def test_case_table(facts, text, ok, unmatched, contradictions):
    result = check(text, facts)
    assert result.unmatched == unmatched
    assert result.contradictions == contradictions
    assert result.ok is ok
    assert result.empty is False


@pytest.mark.parametrize("text", ["", "   ", "<|im_end|>", " <|im_start|> "])
def test_case_61_empty_text_fails(text):
    result = check(text, A)
    assert result.empty is True
    assert result.ok is False


def test_case_61_through_clean():
    assert clean("<|im_end|>", "live") == ""
    assert check(clean("<|im_end|>", "live"), A).empty is True


def test_verdict_check_can_be_switched_off():
    text = "Folding is a small mistake here."
    assert check(text, R).ok is False
    result = check(text, R, verdict_check=False)
    assert result.ok is True
    assert result.contradictions == []


def test_grounding_result_ok_is_all_three_conditions():
    assert GroundingResult(ok=True, unmatched=[]).contradictions == []
    assert GroundingResult(ok=True, unmatched=[]).empty is False


# --------------------------------------------------------------------------
# Verdict check details
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Fold sits inside the solver's margin of error.",
        "The standard error is small here.",
        "This is never a blunder.",
        "It isn't wrong to fold.",
        "Folding is hardly a misplay.",
    ],
)
def test_correct_verdict_allows_excluded_and_negated_terms(text):
    assert check(text, R).contradictions == []


@pytest.mark.parametrize(
    "text,flag",
    [
        ("That was an error.", "error"),
        ("Folding is an inaccuracy.", "inaccuracy"),
        ("Folding is a bad fold.", "bad fold"),
        ("Folding was a misplay.", "misplay"),
    ],
)
def test_correct_verdict_flags_negative_terms(text, flag):
    assert check(text, R).contradictions == [flag]


@pytest.mark.parametrize(
    "text",
    [
        "You played it well.",
        "Well played.",
        "This decision was the best.",
        "You got this right.",
    ],
)
def test_blunder_verdict_flags_praise_of_the_players_action(text):
    assert check(text, Ab).contradictions != []


def test_blunder_verdict_allows_naming_the_best_option():
    assert check("Call was the best option, and folding is a blunder.", Ab).ok


def test_ungraded_verdict_flags_both_lists():
    assert check("Your raise was correct.", B).contradictions == [
        "Your raise was correct"
    ]
    assert check("That raise is a blunder.", B).contradictions == ["blunder"]


# --------------------------------------------------------------------------
# Masking
# --------------------------------------------------------------------------


def _masked_words(text, facts=A):
    masked = _mask(text, facts)
    assert len(masked) == len(text)
    return masked


@pytest.mark.parametrize(
    "text,gone",
    [
        ("On Kd7h2s8d6d now", "Kd7h2s8d6d"),
        ("The 9s and Th", "9s"),
        ("The 10h is here", "10h"),
        ("A 9S shows", "9S"),
        ("The 7\u2665 here", "7\u2665"),
        ("the 9 of spades", "9 of spades"),
        ("T9s and A5 call", "T9s"),
        ("T9s and A5 call", "A5"),
        ("a 3-bet pot", "3-bet"),
        ("a 4bet", "4bet"),
        ("3 of a kind", "3 of a kind"),
        ("the 2nd option", "2nd"),
        ("Option #3 here", "3"),
        ("pick #2", "#2"),
        ("2 options tie", "2"),
        ("a 3-way pot", "3-way"),
    ],
)
def test_mask_removes_non_claim_spans(text, gone):
    masked = _masked_words(text)
    assert gone not in masked
    assert not re.search(r"\d", masked[text.index(gone) : text.index(gone) + len(gone)])


def test_mask_leaves_claims_alone():
    text = "Costs 2bb with 54% and 9 outs"
    assert _masked_words(text) == text


def test_mask_list_marker_only_at_line_start():
    masked = _masked_words("1. Call\n2) Raise\nand 3. here")
    assert "1." not in masked and "2)" not in masked
    assert "3." in masked


@pytest.mark.parametrize(
    "text,facts,masked",
    [
        ("With 33 you", A, False),  # not this hand
        ("With 33 you", P, True),  # this hand
        ("Pocket 33s", P, True),
        ("pocket 77 here", A, True),  # follows "pocket"
        ("a pair of 55 here", A, True),  # follows "pair of"
        ("folds 33% here", P, False),
        ("folds 33 percent", P, False),
        ("costs 33 bb", P, False),
        ("costs 33.5", P, False),
    ],
)
def test_mask_pocket_pair_digits_only_when_they_are_the_hand(text, facts, masked):
    out = _masked_words(text, facts)
    assert ("33" not in out and "77" not in out and "55" not in out) is masked


# --------------------------------------------------------------------------
# extract_numbers
# --------------------------------------------------------------------------


def _pairs(text, facts=None):
    return [(n.value, n.unit) for n in extract_numbers(text, facts)]


D = Decimal


@pytest.mark.parametrize(
    "text,expected",
    [
        (CASES[2][2], [(D("58"), "pct"), (D("4.5"), "bb"), (D("42"), "pct")]),
        (CASES[6][2], [(D(2), "bb")]),
        (CASES[8][2], [(D("0.54"), "none")]),
        (CASES[13][2], [(D(42), "pct"), (D(58), "pct")]),
        (CASES[14][2], [(D(40), "pct"), (D(50), "pct")]),
        (CASES[16][2], [(D(50), "pct")]),
        (CASES[17][2], [(D("0.5"), "pot_frac")]),
        (CASES[18][2], [(D("0.75"), "pot_frac")]),
        (CASES[19][2], [(D(2) / D(3), "pot_frac")]),
        (CASES[38][2], [(D(1000), "none")]),
        (CASES[43][2], [(D("0.15"), "bb")]),
        ("A \u00bd pot bet", [(D("0.5"), "pot_frac")]),
    ],
)
def test_extract_numbers_table(text, expected):
    assert _pairs(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("costs .5bb", [(D("0.5"), "bb")]),
        ("costs -0.15bb", [(D("0.15"), "bb")]),
        ("54 percent", [(D(54), "pct")]),
        ("54 per cent", [(D(54), "pct")]),
        ("54 pct", [(D(54), "pct")]),
        ("54 %", [(D(54), "pct")]),
        ("2 big blind", [(D(2), "bb")]),
        ("2.5 BB", [(D("2.5"), "bb")]),
        ("from 2 to 4.5bb", [(D(2), "bb"), (D("4.5"), "bb")]),
        ("half a big blind", [(D("0.5"), "bb")]),
        ("a third of the time", [(D(100) / D(3), "pct")]),
        ("three-quarters of the pot", [(D("0.75"), "pot_frac")]),
        ("a half-pot bet", [(D("0.5"), "pot_frac")]),
        ("3/4", [(D("0.75"), "ratio")]),
        ("two options and nine outs", [(D(-1), "word")]),
        ("one big blind", [(D(1), "bb")]),
        ("ninety nine percent", [(D(99), "pct")]),
        ("one hundred percent", [(D(100), "pct")]),
        ("two options and one of the best", []),
        ("costs2bb", [(D(2), "bb")]),
    ],
)
def test_extract_numbers_grammar(text, expected):
    assert _pairs(text) == expected


def test_extract_numbers_reports_raw_and_offsets():
    nums = extract_numbers("Calls 40\u201350% here")
    assert [(n.raw, n.start) for n in nums] == [("40", 6), ("50%", 9)]
    assert all(isinstance(n, Number) for n in nums)


def test_extract_numbers_uses_facts_for_pocket_pairs():
    assert _pairs("With 33 here", P) == []
    assert _pairs("With 33 here", A) == [(D(33), "none")]


# --------------------------------------------------------------------------
# clean
# --------------------------------------------------------------------------


def test_clean_drops_incomplete_tail():
    assert clean("Call is best. It wins", "live") == "Call is best."


def test_clean_decimal_point_is_not_a_sentence_end():
    assert clean("Raise to 4.5bb. Then", "live") == "Raise to 4.5bb."


def test_clean_caps_sentences_per_mode():
    text = "One. Two. Three. Four. Five."
    assert clean(text, "live") == "One. Two."
    assert clean(text, "review") == "One. Two. Three. Four."
    assert MAX_SENTENCES == {"live": 2, "review": 4}


def test_clean_strips_chatml_and_whitespace():
    assert clean("  Call   is\nbest.<|im_end|>junk", "live") == "Call is best."
    assert clean("<|im_start|>Call is best.", "live") == "Call is best."


def test_clean_returns_empty_without_a_full_sentence():
    assert clean("Call is best", "live") == ""


def test_bad_mode_raises():
    with pytest.raises(ValueError):
        clean("x.", "chat")
    with pytest.raises(ValueError):
        template_explanation(A, "chat")


# --------------------------------------------------------------------------
# Template goldens
# --------------------------------------------------------------------------

# Postflop correct with a small loss (check behind instead of betting).
C_SMALL = _facts(
    pot_bb=5.5,
    to_call_bb=0.0,
    equity_pct=50.0,
    actions=(
        _act("Check", "check", None, 30.0, 0.05, chosen=True),
        _act("Bet to 2.5bb", "bet", 2.5, 70.0, 0.0, best=True),
    ),
)

# Preflop inaccuracy with a tolerance.
P_INACC = dataclasses.replace(
    P,
    position="BB",
    hand_class="T4o",
    verdict="inaccuracy",
    ev_tolerance_bb=0.3,
    actions=(
        _act("Fold", "fold", None, None, 0.0, best=True),
        _act("Call", "call", None, None, 0.9, chosen=True),
    ),
)

# Reference ranges with a real verdict (schema-valid, not written today).
REF = dataclasses.replace(
    B, verdict="correct", actions=(_act("Raise", "raise", chosen=True),)
)

# Loss rounds to 0 but the action is not best (raw 0.004 vs 0.0).
ALMOST = _facts(
    actions=(
        _act("Fold", "fold", None, 10.0, 0.0, chosen=True),
        _act("Call", "call", None, 90.0, 0.0, best=True),
    ),
)

# No chosen row (defensive).
NO_CHOSEN = _facts(
    actions=(
        _act("Fold", "fold", None, 0.0, 2.0),
        _act("Call", "call", None, 100.0, 0.0, best=True),
    ),
)

GOLDENS = [
    ("A-live", A, "live", "Call was one of the solver's best options here."),
    (
        "A-review",
        A,
        "review",
        "Call was one of the solver's best options here. "
        "The pot was 7.3bb, you had 1.8bb to call and 54% equity. "
        "The solver plays it 58% of the time here.",
    ),
    (
        "Ab-review",
        Ab,
        "review",
        "Fold costs 2bb against the best option, so it is graded a blunder. "
        "The pot was 7.3bb, you had 1.8bb to call and 54% equity. "
        "The solver's best option was Call or Raise to 4.5bb.",
    ),
    (
        "R-live",
        R,
        "live",
        "Fold costs 0.15bb against the best option, and the solver also plays it "
        "45% of the time, so it counts as acceptable.",
    ),
    (
        "P-review",
        P,
        "review",
        "Fold costs 0.37bb against the best option, close enough given the solver's "
        "margin of error of 0.31bb to count as correct. "
        "The solver's best option was Raise to 2.5bb.",
    ),
    (
        "P2-live",
        P2,
        "live",
        "Fold costs 0.05bb against the best option, inside the solver's margin of "
        "error of 0.48bb, so it counts as correct.",
    ),
    (
        "C_SMALL-review",
        C_SMALL,
        "review",
        "Check costs only 0.05bb against the best option, so it counts as correct. "
        "The pot was 5.5bb, nobody had bet and you had 50% equity. "
        "The solver's best option was Bet to 2.5bb.",
    ),
    (
        "P_INACC-live",
        P_INACC,
        "live",
        "Call costs 0.9bb against the best option, even after the solver's margin "
        "of error of 0.3bb, so it is graded an inaccuracy.",
    ),
    (
        "REF-review",
        REF,
        "review",
        "Raise is graded correct against reference ranges, which are approximations.",
    ),
    (
        "L-review",
        L,
        "review",
        "Bet to 3.3bb was not graded by the solver, so there is no EV to compare it against.",
    ),
    (
        "B-live",
        B,
        "live",
        "Raise was not graded by the solver, so there is no EV to compare it against.",
    ),
    (
        "ALMOST-live",
        ALMOST,
        "live",
        "Fold costs almost nothing against the best option, so it counts as correct.",
    ),
    (
        "NO_CHOSEN-review",
        NO_CHOSEN,
        "review",
        "Your action is graded correct. "
        "The pot was 7.3bb, you had 1.8bb to call and 54% equity. "
        "The solver's best option was Call.",
    ),
]


@pytest.mark.parametrize(
    "facts,mode,expected", [g[1:] for g in GOLDENS], ids=[g[0] for g in GOLDENS]
)
def test_template_goldens(facts, mode, expected):
    text = template_explanation(facts, mode)
    assert text == expected
    assert check(text, facts).ok, check(text, facts)


def test_template_live_is_first_review_sentence():
    assert template_explanation(Ab, "live") == (
        "Fold costs 2bb against the best option, so it is graded a blunder."
    )


def test_template_preflop_never_states_a_frequency():
    chosen_best = dataclasses.replace(
        P,
        actions=(
            _act("Raise to 2.5bb", "raise", 2.5, None, 0.0, chosen=True, best=True),
            _act("Fold", "fold", None, None, 0.37),
        ),
    )
    text = template_explanation(chosen_best, "review")
    assert text == "Raise to 2.5bb was the solver's best option here."
    assert "%" not in text


# --------------------------------------------------------------------------
# Template property: seeded fuzz over the contract
# --------------------------------------------------------------------------

_KINDS = ("check", "fold", "call", "bet", "raise", "all_in")
_KIND_WORD = {
    "check": "Check",
    "fold": "Fold",
    "call": "Call",
    "bet": "Bet",
    "raise": "Raise",
    "all_in": "All In",
}
_RAW_CODE = {
    "check": "X",
    "fold": "F",
    "call": "C",
    "bet": "B",
    "raise": "R",
    "all_in": "A",
}
_RANKS = "23456789TJQKA"
_SUITS = "shdc"


def _random_hand_class(rng, street):
    if street != "preflop":
        return rng.choice(
            [None, "high_card", "one_pair", "two_pair", "three_of_a_kind", "flush"]
        )
    a, b = rng.choice(_RANKS), rng.choice(_RANKS)
    return a + b if a == b else a + b + rng.choice("so")


def _random_facts(rng: random.Random) -> DecisionFacts:
    street = rng.choice(("preflop", "flop", "turn", "river"))
    source = rng.choice(("solver", "solver", "solver", "reference", "ungraded"))
    verdict = rng.choice(("correct", "acceptable", "inaccuracy", "blunder", "ungraded"))
    ev_known = source == "solver" and verdict != "ungraded"
    legacy = not ev_known and rng.random() < 0.5
    complete = rng.random() < 0.75
    count = rng.randint(1, 5)
    chosen_index = rng.randrange(count) if rng.random() < 0.9 else None

    raw_losses, rows = [], []
    for i in range(count):
        kind = rng.choice(_KINDS)
        amount = None
        if kind in ("bet", "raise", "all_in") and rng.random() < 0.9:
            amount = round_bb1(rng.uniform(0.1, 150))
        if legacy:
            label = _RAW_CODE[kind] + (
                str(rng.randint(10, 150)) if kind in "bet raise all_in" else ""
            )
        elif amount is not None:
            label = f"{_KIND_WORD[kind]} to {format_number(amount)}bb"
        else:
            label = _KIND_WORD[kind]
        freq = loss = None
        if ev_known and rng.random() < 0.95:
            if street != "preflop":  # preflop frequencies are never facts
                freq = round_pct(rng.random() * 100)
        if ev_known and rng.random() < 0.95:
            loss = rng.choice(
                (0.0, rng.randint(0, 20) * 0.05, rng.uniform(0, 7), 0.004)
            )
        raw_losses.append(loss)
        rows.append((label, kind, amount, freq, loss, i == chosen_index))

    eligible = ev_known and complete
    present = [x for x in raw_losses if x is not None]
    lowest = min(present) if present else None
    actions = tuple(
        ActionFact(
            label=label,
            kind=kind,
            amount_bb=amount,
            freq_pct=freq,
            ev_loss_bb=None if loss is None else round_bb2(loss),
            is_chosen=chosen,
            is_best=bool(eligible and loss is not None and loss == lowest),
        )
        for label, kind, amount, freq, loss, chosen in rows
    )

    postflop = street != "preflop" and not legacy

    def maybe(value):
        return value if postflop and rng.random() < 0.7 else None

    to_call = maybe(rng.choice((0.0, round_bb1(rng.uniform(0.1, 60)))))
    return DecisionFacts(
        decision_id=f"fuzz-{rng.random()}",
        street=street,
        board=()
        if street == "preflop"
        else tuple(rng.choice(_RANKS) + rng.choice(_SUITS) for _ in range(3)),
        hand_class=_random_hand_class(rng, street),
        board_texture="preflop" if street == "preflop" else None,
        position=rng.choice(("BTN", "BB")),
        pot_bb=maybe(round_bb1(rng.uniform(1, 200))),
        to_call_bb=to_call,
        equity_pct=maybe(round_pct(rng.random() * 100)),
        ev_tolerance_bb=(
            round_bb2(rng.uniform(0.1, 0.8))
            if street == "preflop" and ev_known and rng.random() < 0.8
            else None
        ),
        verdict=verdict,
        grading_source=source,
        alternatives_complete=complete,
        actions=actions,
    )


_SENTENCE = re.compile(r"[.!?](?=\s|$)")


def test_template_always_grounds_seeded_fuzz():
    for seed in range(2000):
        rng = random.Random(seed)
        facts = _random_facts(rng)
        for mode in ("live", "review"):
            text = template_explanation(facts, mode)
            where = f"seed={seed} mode={mode} text={text!r}"
            result = check(text, facts)
            assert result.ok, f"{where} {result}"
            assert 1 <= len(_SENTENCE.findall(text)) <= TEMPLATE_SENTENCES[mode], where
            for bad in ("None", "nan", "{", "inf"):
                assert bad not in text, where
            assert template_explanation(facts, mode) == text, where
            assert clean(text, mode) == text, where
            if not facts.ev_known:
                assert "costs" not in text and "best" not in text, where
            if facts.street == "preflop":
                assert "% of the time" not in text, where


# --------------------------------------------------------------------------
# ground()
# --------------------------------------------------------------------------


class EngineDown(Exception):
    pass


class Script:
    """A scripted generate_fn: returns (or raises) one reply per attempt."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.attempts: list[int] = []

    def __call__(self, attempt: int) -> str:
        self.attempts.append(attempt)
        reply = self.replies[len(self.attempts) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


GOOD = "Call was one of the solver's best options here."
BAD = "You have 55% equity."


def test_ground_first_attempt():
    gen = Script(GOOD)
    assert ground(gen, A, "live") == (GOOD, "llm")
    assert gen.attempts == [0]


def test_ground_retry_succeeds():
    gen = Script(BAD, GOOD)
    assert ground(gen, A, "live") == (GOOD, "llm_retry")
    assert gen.attempts == [0, 1]


@pytest.mark.parametrize("mode", ["live", "review"])
def test_ground_falls_back_to_template(mode):
    gen = Script(BAD, BAD)
    assert ground(gen, A, mode) == (template_explanation(A, mode), "template")
    assert gen.attempts == [0, 1]


def test_ground_empty_then_good():
    gen = Script("<|im_end|>", GOOD)
    assert ground(gen, A, "live") == (GOOD, "llm_retry")


def test_ground_contradiction_then_good():
    gen = Script("Calling is wrong here.", GOOD)
    assert ground(gen, A, "live") == (GOOD, "llm_retry")


def test_ground_checks_the_cleaned_text():
    reply = "Call is fine. You have 54% equity. You have 55% equity."
    gen = Script(reply)
    assert ground(gen, A, "live") == ("Call is fine. You have 54% equity.", "llm")


def test_ground_engine_error_on_first_attempt_propagates():
    gen = Script(EngineDown("down"), GOOD)
    with pytest.raises(EngineDown):
        ground(gen, A, "live")
    assert gen.attempts == [0]


def test_ground_engine_error_on_retry_propagates():
    gen = Script(BAD, EngineDown("down"))
    with pytest.raises(EngineDown):
        ground(gen, A, "live")
    assert gen.attempts == [0, 1]


def test_ground_bad_mode_raises_before_generating():
    gen = Script(GOOD)
    with pytest.raises(ValueError):
        ground(gen, A, "chat")
    assert gen.attempts == []


def test_ground_logs_failures_without_text(caplog):
    gen = Script(BAD, BAD)
    with caplog.at_level(logging.INFO, logger="api.coach.grounding"):
        ground(gen, A, "live")
    records = [r for r in caplog.records if r.name == "api.coach.grounding"]
    assert [r.attempt for r in records] == [0, 1]
    assert records[0].decision_id == "d-1"
    assert records[0].unmatched == ["55%"]
    assert all(BAD not in r.getMessage() for r in records)


# --------------------------------------------------------------------------
# Adversarial regression corpus (PR #67 test report)
#
# Every bypass the adversarial tester found is a case here. FB mirrors the
# real fact set from the report: flop 6s5d4h, BTN, Fold chosen, blunder,
# numbers() = [11.8, 2.7, 54.1, 0.0, 3.65, 99.2, 11.3, 0.8].
# --------------------------------------------------------------------------

FB = _facts(
    board=("6s", "5d", "4h"),
    position="BTN",
    pot_bb=11.8,
    to_call_bb=2.7,
    equity_pct=54.1,
    verdict="blunder",
    actions=(
        _act("Fold", "fold", None, 0.0, 3.65, chosen=True),
        _act("Call", "call", None, 99.2, 0.0, best=True),
        _act("Raise to 11.3bb", "raise", 11.3, 0.8, 0.0, best=True),
    ),
)

# FB with 50% equity, so "half your equity" would equal a fact if read as 50%.
FB50 = dataclasses.replace(FB, equity_pct=50.0)

# Preflop 22 (pocket pair hand used as cover).
P22 = dataclasses.replace(P, hand_class="22")

# Blunder with Call chosen.
CB = dataclasses.replace(
    FB,
    actions=(
        _act("Fold", "fold", None, 99.2, 0.0, best=True),
        _act("Call", "call", None, 0.8, 3.65, chosen=True),
    ),
)

# Inaccuracy with Fold chosen.
FI = dataclasses.replace(FB, verdict="inaccuracy")


def test_regression_fixture_numbers():
    assert sorted(FB.numbers()) == sorted([11.8, 2.7, 54.1, 0.0, 3.65, 99.2, 11.3, 0.8])


@pytest.mark.parametrize(
    "facts,text",
    [
        # BLOCKING: unit spellings and unitless numbers.
        (FB, "Folding costs 0 BBs."),
        (FB, "Folding costs 0 big-blinds."),
        (FB, "Folding costs 0 blinds."),
        (FB, "Folding costs 0 blind."),
        (FB, "Folding here costs 0."),
        (FB, "Folding costs 0.0 in EV."),
        (FB, "Folding costs 0.8 blinds."),
        (FB, "You had 54.1 equity."),
        (FB, "Raising to 11.3bb works 0.8 of the time."),
        (FB, "Your equity is 0.992 here."),  # Call's frequency, not equity
        (FB, "Your equity is 0.0 here."),
        (FB, "The solver calls 3/4 of these."),
        # Number words without a unit.
        (FB, "Your equity is about fifty-five."),
        (FB, "You were getting three-to-one odds."),
        (FB, "You had nine outs."),
        (FB50, "Folding loses half your equity."),
        (FB, "Folding throws away zero."),
        (FB, "Calling wins twice as often."),
        # Ordinals used as values.
        (FB, "This is the 54th percentile."),
        (FB, "You are 3rd to act and lose a 12th of the pot."),
        (FB, "Your hand is in the 1st percentile."),
        # Masks must take whole tokens.
        (FB, "#11.8 is the pot."),
        (FB, "Option 3.65 is fold."),
        (FB, "Fold loses 2.5s worth."),
        (FB, "Calling with 2.7 cards costs 3.65bb."),
        # Hand notation used as cover.
        (P22, "Your equity with 22 is 22 here."),
        (P22, "With 22 you win 22 times in 100."),
    ],
)
def test_regression_bypasses_fail(facts, text):
    result = check(text, facts, verdict_check=False)
    assert result.ok is False, result
    assert result.unmatched, result


def test_known_limit_value_level_matching():
    # "11.8 blinds" is 11.8bb, which is the pot: a real bb fact used as a
    # loss. Telling which fact a number refers to is out of scope (Known
    # limits); the unit itself is now recognised either way.
    assert check("Folding costs 11.8 blinds.", FB).ok
    assert check("Folding costs 11.8bb.", FB).ok


def test_regression_clean_boundary_unitless_zero_fails():
    text = clean("First. Second costs 0.\n15bb", "live")
    assert text == "First. Second costs 0."
    assert check(text, FB).ok is False


@pytest.mark.parametrize(
    "facts,text",
    [
        (FB, "Folding costs 3.65 BBs."),
        (FB, "Folding costs 3.65 bbs."),
        (FB, "Folding costs 3.65 big-blinds."),
        (FB, "Folding costs 3.65 Big Blinds."),
        (FB, "Folding costs 3.65 blinds."),
        (FB, "The pot was 11.8 blinds."),
        (FB, "You had 54.1 per cent equity."),
        (FB, "You had 54.1 Percent equity."),
        (FB, "Your equity is 0.541 here."),
        (FB, "Fold costs 3.65bb; the 6s 5d 4h board gives Call 99.2%."),
        (FB, "On 6s 5d 4h you have one pair."),
        (FB, "Call is one of the best options here."),
        (FB, "Two pair or three of a kind would raise; a three-bet is rare."),
        (FB, "Nobody folds here and no one should."),
        (FB, "Calling is the better one here."),
        (FB, "Your 1st choice, Option 2, is the wrong one."),
        (P22, "With 22 on the button, folding costs 0.37bb."),
        (P22, "Pocket 22s are close to a fold."),
        (P22, "Holding 22, the solver raises to 2.5bb."),
    ],
)
def test_regression_legitimate_text_still_grounds(facts, text):
    result = check(text, facts, verdict_check=False)
    assert result.ok, result


@pytest.mark.parametrize(
    "facts,text",
    [
        (FB, "Folding was correct here."),
        (FB, "Folding here is the right move."),
        (FB, "Good fold."),
        (FB, "That was a great fold."),
        (FB, "You made the right decision."),
        (FB, "That was a great play."),
        (FB, "This is the best play."),
        (FB, "This was not a mistake."),
        (FB, "Folding wasn\u2019t a mistake."),
        (FB, "There is no mistake here."),
        (FB, "Your fold was great."),
        (CB, "Calling was the correct play."),
        (CB, "Nice call."),
        (FI, "Folding isn't an inaccuracy."),
        (FI, "Your fold wasn't wrong at all."),
        (FB, "Calling is the best play, but folding is right too."),
    ],
)
def test_regression_praise_on_a_bad_verdict_is_flagged(facts, text):
    assert check(text, facts).contradictions, text


@pytest.mark.parametrize(
    "facts,text",
    [
        (FB, "Call was the best option."),
        (FB, "Your fold was not correct."),
        (FB, "Folding isn\u2019t correct here."),
        (FB, "Folding gives up too much; the solver calls."),
        (FB, "The best play was to call, so folding is a blunder."),
        (FI, "Folding is slightly worse but not a blunder."),
        (FB, "It's not just a mistake, it's a blunder."),
    ],
)
def test_regression_honest_text_on_a_bad_verdict_is_not_flagged(facts, text):
    assert check(text, facts).contradictions == [], text


@pytest.mark.parametrize(
    "text",
    [
        "Folding would have been a mistake here.",
        "Calling wasn\u2019t a mistake.",
        "A common mistake is to fold here, but calling is right.",
        "The wrong-way risk is low; calling is fine.",
    ],
)
def test_regression_correct_verdict_false_positives(text):
    assert check(text, A).contradictions == [], text


@pytest.mark.parametrize(
    "text",
    [
        "Calling would be a mistake here.",
        "Calling was a mistake.",
        "Calling isn\u2019t right; a mistake.",
    ],
)
def test_regression_correct_verdict_still_flags_the_chosen_action(text):
    assert check(text, A).contradictions, text


# --------------------------------------------------------------------------
# Re-test regression corpus (PR #67 re-test of 46a92ba)
# --------------------------------------------------------------------------

P87 = dataclasses.replace(P, hand_class="87s")
P44 = dataclasses.replace(P, hand_class="44")
P98O = dataclasses.replace(P, hand_class="98o")


@pytest.mark.parametrize(
    "facts,text",
    [
        # BLOCKING: an exempt number word followed by a unit is the value 1.
        (FB, "Calling costs only one big blind."),
        (FB, "Calling costs the one big blind you posted."),
        (FB, "Calling costs this one big blind."),
        (FB, "That one bb matters."),
        (FB, "Each one bb counts."),
        (FB, "Folding costs only one percent."),
        (FB, "It costs no one percent."),
        # "a big blind" is 1bb, like "half a big blind" is 0.5bb.
        (FB, "Folding costs a big blind."),
        (FB, "Folding costs a bb."),
        (FB, "Folding costs an extra big blind."),
        # The equity fraction needs an equity context.
        (FB, "Folding costs 0.541."),
        (FB, "Bet 0.541 of the pot."),
        # Only the decision's own hand is exempt, never a value.
        (P87, "With 87s you lose 87 times."),
        (P87, "87s folds 87% here."),
        (P87, "With 76s, folding costs 0.37bb."),
        (P44, "44 is worth 44."),
        (P44, "With 44 you have 44 in the pot."),
        (P44, "Holding 44, raise 44 times."),
        (P22, "Holding 22 is worth 22."),
        (FB, "You are 5th-percentile."),
    ],
)
def test_retest_bypasses_fail(facts, text):
    result = check(text, facts, verdict_check=False)
    assert result.ok is False, result


def test_retest_one_unit_is_the_value_one():
    one = dataclasses.replace(
        FB,
        actions=(
            _act("Fold", "fold", None, 0.0, 1.0, chosen=True),
            _act("Call", "call", None, 99.2, 0.0, best=True),
        ),
    )
    assert check("Folding costs only one big blind.", one).ok
    assert check("Folding costs a big blind.", one).ok
    assert check("Folding costs an extra big blind.", one).ok


@pytest.mark.parametrize(
    "facts,text",
    [
        (P87, "With 87s from the BTN, folding costs 0.37bb."),
        (P87, "Fold with 87s is correct here."),
        (P87, "Holding 8-7s, you should raise to 2.5bb instead."),
        (P87, "87 suited is a raise from the button."),
        (P98O, "98o is a fold; 98 offsuit and 9-8o are the same hand."),
        (P44, "44 is a hand the solver plays this way from the BB."),
        (P44, "Pocket 44 is a raise; with 44s you raise to 2.5bb."),
        (FB, "Folding costs a few big blinds."),
        (FB, "Folding costs a couple of big blinds."),
        (FB, "Folding costs one of your 11.8 big blinds."),
        (FB, "Your equity of 0.541 is enough."),
    ],
)
def test_retest_good_text_grounds(facts, text):
    result = check(text, facts, verdict_check=False)
    assert result.ok, result


@pytest.mark.parametrize(
    "facts,text",
    [
        (FB, "Nice laydown."),
        (FB, "Folding was hardly a mistake."),
        (FB, "This is no real mistake."),
        (FB, "Folding was reasonable."),
        (FB, "Folding was defensible."),
        (FB, "Great job folding."),
        (FB, "You were right to fold."),
    ],
)
def test_retest_praise_on_a_bad_verdict_is_flagged(facts, text):
    assert check(text, facts).contradictions, text


@pytest.mark.parametrize(
    "text",
    [
        "Calling instead of folding would be a mistake.",
        "Raising or calling would both be mistakes.",
    ],
)
def test_retest_counterfactual_naming_the_chosen_action_is_flagged(text):
    assert check(text, A).contradictions, text


@pytest.mark.parametrize(
    "text", ["Calling here is a leak.", "Calling was a costly misstep."]
)
def test_retest_correct_verdict_flags_leak_and_misstep(text):
    assert check(text, A).contradictions, text


# --------------------------------------------------------------------------
# D11 (#83, S1): an option's cost stated without naming that option
# --------------------------------------------------------------------------

# Preflop BTN Raise, the best option; Fold costs 0.82bb (inside nothing).
S1_PF = _facts(
    street="preflop", board=(), hand_class="A5s", board_texture="preflop", position="BTN",
    pot_bb=None, to_call_bb=None, equity_pct=None, ev_tolerance_bb=0.39,
    actions=(
        _act("Fold", "fold", None, None, 0.82),
        _act("Raise to 2.5bb", "raise", 2.5, None, 0.0, chosen=True, best=True),
    ),
)
# Preflop BB Call, the best option; Fold costs 0.91bb.
S1_BB = dataclasses.replace(
    S1_PF, position="BB", hand_class="Q7o",
    actions=(
        _act("Fold", "fold", None, None, 0.91),
        _act("Call", "call", None, None, 0.0, chosen=True, best=True),
    ),
)
# Flop: Raise chosen, tied best with Call; Fold costs 0.8bb.
S1_TIE = _facts(
    actions=(
        _act("Fold", "fold", None, 0.0, 0.8),
        _act("Call", "call", None, 98.0, 0.0, best=True),
        _act("Raise to 4.5bb", "raise", 4.5, 2.0, 0.0, chosen=True, best=True),
    ),
)
# Flop: Call chosen (0.3bb, inaccuracy), Fold best, Raise costs 1.2bb.
S1_NB = _facts(
    verdict="inaccuracy",
    actions=(
        _act("Fold", "fold", None, 60.0, 0.0, best=True),
        _act("Call", "call", None, 30.0, 0.3, chosen=True),
        _act("Raise to 4.5bb", "raise", 4.5, 10.0, 1.2),
    ),
)
# Fold's cost equals the to-call amount (1.8bb): the number is not Fold's alone.
S1_SHARED = _facts(
    actions=(
        _act("Fold", "fold", None, 0.0, 1.8),
        _act("Call", "call", None, 100.0, 0.0, chosen=True, best=True),
    ),
)
# Two other options share one cost: naming either one is enough.
S1_TWO = _facts(
    to_call_bb=0.0,
    actions=(
        _act("Check", "check", None, 70.0, 0.0, chosen=True, best=True),
        _act("Bet to 3.6bb", "bet", 3.6, 20.0, 0.25),
        _act("Bet to 7.3bb", "bet", 7.3, 10.0, 0.25),
    ),
)
S1_UNKNOWN = dataclasses.replace(S1_NB, grading_source="reference")
# Turn: Fold chosen and best; Call costs 0.25bb, Raise 0.2bb.
S1_FOLD = _facts(
    actions=(
        _act("Fold", "fold", None, 70.0, 0.0, chosen=True, best=True),
        _act("Call", "call", None, 20.0, 0.25),
        _act("Raise to 9bb", "raise", 9.0, 10.0, 0.2),
    ),
)

S1_CASES = [
    # --- flagged: the cost is stated, but its option is not named ---
    ("You raised to 2.5bb, which was the solver's best option, costing 0.82bb.", S1_PF, ["0.82bb"]),
    ("The solver's best option was to call, as it cost 0.91bb.", S1_BB, ["0.91bb"]),
    ("You called, and it costs 0.91 big blinds.", S1_BB, ["0.91 big blinds"]),
    ("You raised to 2.5bb, the best option. It costs only 0.82bb.", S1_PF, ["0.82bb"]),
    # The named option is the wrong one: Call is best, 0.8bb is Fold's.
    ("You raised to 4.5bb, one of the best options; calling would cost 0.8bb.", S1_TIE, ["0.8bb"]),
    # Raise's cost moved onto the chosen Call.
    ("You called, costing 1.2bb, an inaccuracy.", S1_NB, ["1.2bb"]),
    ("You raised to 2.5bb, costing 0.82bb", S1_PF, ["0.82bb"]),  # no full stop
    ("You raised to 4.5bb! Calling was best? It costs 0.8bb.", S1_TIE, ["0.8bb"]),
    # Reversed: the owner is named only as the baseline ("more than Fold").
    ("The solver's best option was to Call, costing 0.91bb more than Fold.", S1_BB, ["0.91bb"]),
    ("You called, costing 0.91bb more than folding.", S1_BB, ["0.91bb"]),
    # "less than <option>" is true ("Call cost 0.91bb less than folding").
    ("You called, which cost 0.91bb less than folding.", S1_BB, []),
    # "compared with" can be either way round, so it is left alone.
    ("Calling cost 0.91bb compared with Fold.", S1_BB, []),
    ("This is a big loss compared to folding, which would have cost 0.91bb.", S1_BB, []),
    # "saves" on a best action is true against every other option (v4's Why line).
    ("You raised to 2.5bb, saving 0.82bb.", S1_PF, []),
    ("Raising saved you 0.82bb, the solver's best option.", S1_PF, []),
    ("You called; it saves 0.91bb compared with folding.", S1_BB, []),
    ("You folded, saving 0.2bb compared with raising.", S1_FOLD, []),
    ("You folded, saving 0.2bb.", S1_FOLD, []),
    # ... but naming the wrong option is still wrong: against Call it saves 0.25bb.
    ("You folded, saving 0.2bb compared with Call.", S1_FOLD, ["0.2bb"]),
    ("You folded, the best option, saving 0.25bb compared with Call.", S1_FOLD, []),
    # ... and a chosen action that was not best saves nothing.
    ("You called, saving 1.2bb.", S1_NB, ["1.2bb"]),
    # Known false positive: the option is named only in the sentence before.
    ("Fold was the other option. It would cost 0.82bb.", S1_PF, ["0.82bb"]),
    # --- passes ---
    ("You raised to 2.5bb, the solver's best option; Fold would cost 0.82bb more.", S1_PF, []),
    ("You raised to 2.5bb. Fold would cost 0.82bb more than Raise to 2.5bb.", S1_PF, []),
    ("Fold would cost 0.82bb more than raising, so you raised.", S1_PF, []),
    ("Folding would have cost 0.82bb, so raising was the solver's best option.", S1_PF, []),
    ("You called; laying it down would cost 0.91bb.", S1_BB, []),
    ("You raised to 4.5bb, one of the best options; folding would cost 0.8bb.", S1_TIE, []),
    ("You called, which costs 0.3bb against the best option; raising would cost 1.2bb.", S1_NB, []),
    ("You called, which costs 0.3bb against the best option, an inaccuracy.", S1_NB, []),
    # Pot, to-call and label amounts are not option costs.
    ("You raised to 4.5bb into a 7.3bb pot, facing 1.8bb.", S1_TIE, []),
    # A value that is also another fact (to-call 1.8bb) is ambiguous, never flagged.
    ("You called the 1.8bb bet, the solver's best option.", S1_SHARED, []),
    ("You checked, the best option; betting would cost 0.25bb.", S1_TWO, []),
    ("You checked, the best option, which cost 0.25bb.", S1_TWO, ["0.25bb"]),
    # No numbers, or EV unknown: nothing to attribute.
    ("You raised to 2.5bb, the solver's best option.", S1_PF, []),
    ("You called; this was graded against reference ranges.", S1_UNKNOWN, []),
]


@pytest.mark.parametrize("text, facts, expected", S1_CASES)
def test_misattributed_option_costs(text, facts, expected):
    result = check(text, facts)
    assert result.misattributed == expected
    if expected:
        assert not result.ok
        assert not result.unmatched  # the number itself is a real fact


def test_misattribution_is_reported_separately_from_numbers_and_verdict():
    result = check("You raised to 2.5bb, the best option, costing 0.82bb.", S1_PF)
    assert result == GroundingResult(ok=False, unmatched=[], contradictions=[], misattributed=["0.82bb"])


def test_misattribution_check_still_runs_with_the_verdict_check_off():
    # verdict_check=False is #56's numbers-only mode; attribution is checked there too.
    result = check("You raised to 2.5bb, costing 0.82bb.", S1_PF, verdict_check=False)
    assert result.misattributed == ["0.82bb"] and not result.ok


def test_ground_retries_a_misattributed_cost_then_uses_the_good_retry():
    texts = iter([
        "You raised to 2.5bb, the solver's best option, costing 0.82bb.",
        "You raised to 2.5bb, the solver's best option; Fold would cost 0.82bb more.",
    ])
    text, source = ground(lambda attempt: next(texts), S1_PF, "live")
    assert source == "llm_retry"
    assert "Fold would cost" in text


@pytest.mark.parametrize("facts", [S1_PF, S1_BB, S1_TIE, S1_NB, S1_SHARED, S1_TWO, S1_UNKNOWN, S1_FOLD, A, Ab, R])
@pytest.mark.parametrize("mode", ["live", "review"])
def test_templates_never_misattribute(facts, mode):
    result = check(template_explanation(facts, mode), facts)
    assert result.misattributed == [] and result.ok
