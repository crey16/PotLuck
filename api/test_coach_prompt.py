"""Tests for the coach fact contract (api/coach/facts.py) and prompt builder
(api/coach/prompt.py), issue #55.

Every fixture below is a decision row in the shape ``_fetch_decision_review``
in api/play.py returns (``to_jsonb`` dicts). Solver values come from the real
pack (see the one test that rebuilds fixture A through ``grade_decision``).
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import random
import re
from decimal import Decimal
from uuid import UUID

import pytest

from api.coach.facts import (
    ActionFact,
    DecisionFacts,
    facts_from_rows,
    round_bb1,
    round_bb2,
    round_pct,
)

# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

DECISION_ID = "11111111-2222-3333-4444-555555555555"


def _action(code, ordinal, label, kind, amount, freq, loss, chosen):
    return {
        "action_code": code,
        "ordinal": ordinal,
        "action_label": label,
        "action_kind": kind,
        "amount_bb": amount,
        "frequency": freq,
        "ev_bb": None,
        "ev_loss_bb": loss,
        "is_chosen": chosen,
    }


# A. Solver flop, Kd7h2s#0 path 0: BB facing 1.8bb into 5.5bb, chose Call.
ROW_A = {
    "id": DECISION_ID,
    "street": "flop",
    "board_cards": ["Kd", "7h", "2s"],
    "hand_class": "one_pair",
    "board_texture": "unpaired_rainbow_disconnected",
    "position": "BB",
    "action_context": {
        "pot_bb": 7.3,
        "to_call_bb": 1.8,
        "hero_in_position": False,
        "facing_bet": True,
        "total_bets_chips": [0, 18],
        "equity": 0.541176,
        "available_action_codes": ["F", "C", "R45"],
        "script_before_decision": [{"t": "a", "v": "B18"}],
    },
    "verdict": "correct",
    "grading_source": "solver",
    "alternatives_complete": True,
}
ACTIONS_A = [
    _action("F", 0, "Fold", "fold", None, 0.0, 2.0, False),
    _action("C", 1, "Call", "call", None, 0.58431373, 0.0, True),
    _action("R45", 2, "Raise to 4.5bb", "raise", 4.5, 0.41568627, 0.0, False),
]

# B. Legacy (M6 archive) preflop: reference-sourced, ungraded, one raw-code row.
ROW_B = {
    "id": DECISION_ID,
    "street": "preflop",
    "board_cards": [],
    "hand_class": "AKs",
    "board_texture": None,
    "position": "BTN",
    "action_context": {
        "legacy_attempt_payload": {"action": "R25"},
        "legacy_attempt_is_correct": True,
        "claimed_solve_pack_id": None,
        "source_association_verified": False,
        "board_snapshot_complete": False,
    },
    "verdict": "ungraded",
    "grading_source": "reference",
    "alternatives_complete": False,
}
ACTIONS_B = [_action("R25", 0, "R25", "raise", None, None, None, True)]

# C. Legacy postflop: says "solver" but is ungraded, and stores UNVERIFIED
# client frequency and loss that must never reach the prompt.
ROW_C = {
    "id": DECISION_ID,
    "street": "flop",
    "board_cards": ["Kd", "7h", "2s"],
    "hand_class": None,
    "board_texture": None,
    "position": "BTN",
    "action_context": {
        "legacy_attempt_payload": {"action": "B33"},
        "legacy_attempt_is_correct": False,
        "claimed_solve_pack_id": "potluck:m6",
        "source_association_verified": False,
        "board_snapshot_complete": True,
    },
    "verdict": "ungraded",
    "grading_source": "solver",
    "alternatives_complete": False,
}
ACTIONS_C = [_action("B33", 0, "B33", "bet", 3.3, 0.31, 0.35, True)]

# Schema-valid but never written today: grading_source "ungraded".
ROW_UNGRADED = {
    "id": DECISION_ID,
    "street": "turn",
    "board_cards": ["Kd", "7h", "2s", "4d"],
    "hand_class": "one_pair",
    "board_texture": "unpaired_two-tone_disconnected",
    "position": "BB",
    "action_context": {},
    "verdict": "ungraded",
    "grading_source": "ungraded",
    "alternatives_complete": True,
}
ACTIONS_UNGRADED = [
    _action("X", 0, "Check", "check", None, 0.6, 0.0, True),
    _action("B33", 1, "Bet to 3.3bb", "bet", 3.3, 0.4, 0.25, False),
]


def _preflop_btn(notation, raise_loss, fold_loss, se, verdict, chosen="f"):
    row = {
        "id": DECISION_ID,
        "street": "preflop",
        "board_cards": [],
        "hand_class": notation,
        "board_texture": "preflop",
        "position": "BTN",
        "action_context": {
            "scenario_id": "solved:srp-btn-bb:BTN",
            "notation": notation,
            "facing_action": "unopened",
            "available_action_codes": ["r", "f"],
            "ev_standard_error_bb": se,
        },
        "verdict": verdict,
        "grading_source": "solver",
        "alternatives_complete": True,
    }
    actions = [
        _action("r", 0, "Raise to 2.5bb", "raise", 2.5,
                1.0 if raise_loss == 0 else 0.0, raise_loss, chosen == "r"),
        _action("f", 1, "Fold", "fold", None,
                1.0 if fold_loss == 0 else 0.0, fold_loss, chosen == "f"),
    ]
    return row, actions


# Real pack values: BTN 33 Fold loses 0.367 with SE 0.314 -> correct.
ROW_33, ACTIONS_33 = _preflop_btn("33", 0.0, 0.367, 0.314, "correct")
# BTN 32o Fold: 0.051 with SE 0.484 -> correct.
ROW_32O, ACTIONS_32O = _preflop_btn("32o", 0.0, 0.051, 0.484, "correct")
# BTN A5s Fold: 0.819 with SE 0.305 -> resolved 0.514 -> inaccuracy.
ROW_A5S, ACTIONS_A5S = _preflop_btn("A5s", 0.0, 0.819, 0.305, "inaccuracy")
# A non-best action whose loss rounds to 0 at 2 dp.
ROW_TINY, ACTIONS_TINY = _preflop_btn("72o", 0.0, 0.004, 0.285, "correct")

# Postflop acceptable: river Kd7h2s#21 path 1.1.1, chose Fold (45%, 0.15bb).
ROW_RIVER = {
    "id": DECISION_ID,
    "street": "river",
    "board_cards": ["Kd", "7h", "2s", "4d", "3c"],
    "hand_class": "one_pair",
    "board_texture": "unpaired_two-tone_disconnected",
    "position": "BTN",
    "action_context": {
        "pot_bb": 69.8,
        "to_call_bb": 20.9,
        "hero_in_position": True,
        "facing_bet": True,
        "total_bets_chips": [426, 217],
        "equity": 0.231373,
        "available_action_codes": ["F", "C", "A897"],
        "script_before_decision": [{"t": "a", "v": "R348"}],
    },
    "verdict": "acceptable",
    "grading_source": "solver",
    "alternatives_complete": True,
}
ACTIONS_RIVER = [
    _action("F", 0, "Fold", "fold", None, 0.44705882, 0.15, True),
    _action("C", 1, "Call", "call", None, 0.55294118, 0.0, False),
    _action("A897", 2, "All In to 89.7bb", "all_in", 89.7, 0.0, 12.75, False),
]

# Postflop inaccuracy on a monotone river, nothing to call.
ROW_MONO_RIVER = {
    **ROW_RIVER,
    "board_cards": ["Kd", "7h", "2s", "8d", "6d"],
    "board_texture": "unpaired_monotone_disconnected",
    "verdict": "inaccuracy",
    "action_context": {**ROW_RIVER["action_context"], "to_call_bb": 0.0,
                       "facing_bet": False, "pot_bb": 12.0},
}
ACTIONS_MONO_RIVER = [
    _action("X", 0, "Check", "check", None, 0.1, 0.6, True),
    _action("B60", 1, "Bet to 6bb", "bet", 6.0, 0.9, 0.0, False),
]


def _facts(row, actions):
    return facts_from_rows(copy.deepcopy(row), copy.deepcopy(actions))


ALL_FIXTURES = {
    "A": (ROW_A, ACTIONS_A),
    "B": (ROW_B, ACTIONS_B),
    "C": (ROW_C, ACTIONS_C),
    "ungraded": (ROW_UNGRADED, ACTIONS_UNGRADED),
    "33": (ROW_33, ACTIONS_33),
    "32o": (ROW_32O, ACTIONS_32O),
    "A5s": (ROW_A5S, ACTIONS_A5S),
    "tiny": (ROW_TINY, ACTIONS_TINY),
    "river": (ROW_RIVER, ACTIONS_RIVER),
    "mono_river": (ROW_MONO_RIVER, ACTIONS_MONO_RIVER),
}
EV_UNKNOWN_FIXTURES = ["B", "C", "ungraded"]


# --------------------------------------------------------------------------
# Task 1: rounding helpers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fn, value, expected",
    [
        (round_bb1, 0.15, 0.2),
        (round_bb1, 0.25, 0.3),
        (round_bb1, 7.3, 7.3),
        (round_bb2, 0.15, 0.15),
        (round_bb2, 0.005, 0.01),
        (round_bb2, 0.367, 0.37),
        (round_bb2, 0.314, 0.31),
        (round_pct, 54.1176, 54.0),
        (round_pct, 0.5, 1.0),
        (round_pct, 99.6, 100.0),
        (round_pct, 44.705882, 45.0),
    ],
)
def test_rounding_helpers_round_half_up_on_decimal_repr(fn, value, expected):
    result = fn(value)
    assert result == expected
    assert isinstance(result, float)


def test_rounding_helpers_disagree_with_builtin_round_where_it_matters():
    # The reason the helpers exist: float error and banker's rounding.
    assert round(0.15, 1) == 0.1 and round_bb1(0.15) == 0.2
    assert round(0.25, 1) == 0.2 and round_bb1(0.25) == 0.3
    assert round(0.5) == 0 and round_pct(0.5) == 1.0


# --------------------------------------------------------------------------
# Task 2: contract shape
# --------------------------------------------------------------------------


def test_action_fact_fields_in_contract_order():
    assert [f.name for f in dataclasses.fields(ActionFact)] == [
        "label", "kind", "amount_bb", "freq_pct", "ev_loss_bb",
        "is_chosen", "is_best",
    ]


def test_decision_facts_fields_in_contract_order():
    assert [f.name for f in dataclasses.fields(DecisionFacts)] == [
        "decision_id", "street", "board", "hand_class", "board_texture",
        "position", "pot_bb", "to_call_bb", "equity_pct", "ev_tolerance_bb",
        "verdict", "grading_source", "alternatives_complete", "actions",
    ]


def test_facts_are_frozen():
    facts = _facts(ROW_A, ACTIONS_A)
    with pytest.raises(dataclasses.FrozenInstanceError):
        facts.verdict = "blunder"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        facts.actions[0].is_best = True  # type: ignore[misc]


def _bare_facts(**overrides):
    base = dict(
        decision_id="d", street="flop", board=("Kd", "7h", "2s"),
        hand_class=None, board_texture=None, position="BB",
        pot_bb=None, to_call_bb=None, equity_pct=None, ev_tolerance_bb=None,
        verdict="correct", grading_source="solver",
        alternatives_complete=True, actions=(),
    )
    base.update(overrides)
    return DecisionFacts(**base)


@pytest.mark.parametrize(
    "source, verdict, expected",
    [
        ("solver", "correct", True),
        ("solver", "acceptable", True),
        ("solver", "inaccuracy", True),
        ("solver", "blunder", True),
        ("solver", "ungraded", False),
        ("reference", "correct", False),
        ("reference", "blunder", False),
        ("reference", "ungraded", False),
        ("ungraded", "ungraded", False),
    ],
)
def test_ev_known_truth_table(source, verdict, expected):
    assert _bare_facts(grading_source=source, verdict=verdict).ev_known is expected


# --------------------------------------------------------------------------
# Task 3: facts_from_rows, fixture A
# --------------------------------------------------------------------------

EXPECTED_A = DecisionFacts(
    decision_id=DECISION_ID,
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
    actions=(
        ActionFact("Fold", "fold", None, 0.0, 2.0, False, False),
        ActionFact("Call", "call", None, 58.0, 0.0, True, True),
        ActionFact("Raise to 4.5bb", "raise", 4.5, 42.0, 0.0, False, True),
    ),
)


def test_facts_from_rows_fixture_a_exact():
    assert _facts(ROW_A, ACTIONS_A) == EXPECTED_A


def test_fixture_a_is_real_pack_output():
    from api.play_solver import grade_decision

    grade = grade_decision("Kd7h2s", 0, "0", "C")
    row = {**grade, "id": UUID(DECISION_ID), "position": "BB"}
    assert facts_from_rows(row, grade["actions"]) == EXPECTED_A
    # A grade dict carries its own actions, so they may be omitted.
    assert facts_from_rows(row) == EXPECTED_A


# --------------------------------------------------------------------------
# Task 4: preflop solver rows
# --------------------------------------------------------------------------


def test_preflop_33_fold_loss_and_tolerance():
    facts = _facts(ROW_33, ACTIONS_33)
    assert facts.board == ()
    assert facts.pot_bb is None and facts.to_call_bb is None
    assert facts.equity_pct is None
    assert facts.ev_tolerance_bb == 0.31
    fold = facts.actions[1]
    assert fold.is_chosen and fold.ev_loss_bb == 0.37 and not fold.is_best
    assert facts.actions[0].is_best and facts.actions[0].amount_bb == 2.5


def test_preflop_32o_fold_loss():
    facts = _facts(ROW_32O, ACTIONS_32O)
    assert facts.actions[1].ev_loss_bb == 0.05
    assert facts.ev_tolerance_bb == 0.48


# --------------------------------------------------------------------------
# Task 5: legacy and ungraded rows
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", EV_UNKNOWN_FIXTURES)
def test_ev_unknown_rows_carry_no_ev_or_frequency(name):
    facts = _facts(*ALL_FIXTURES[name])
    assert facts.ev_known is False
    assert facts.ev_tolerance_bb is None
    for action in facts.actions:
        assert action.freq_pct is None
        assert action.ev_loss_bb is None
        assert action.is_best is False


def test_fixture_c_keeps_grading_source_and_amount_as_stored():
    facts = _facts(ROW_C, ACTIONS_C)
    assert facts.grading_source == "solver"
    assert facts.hand_class is None and facts.board_texture is None
    assert facts.actions == (ActionFact("B33", "bet", 3.3, None, None, True, False),)


def test_incomplete_alternatives_mean_nothing_is_best_even_when_ev_known():
    row = {**ROW_A, "alternatives_complete": False}
    facts = _facts(row, [ACTIONS_A[1]])
    assert facts.ev_known
    assert facts.actions[0].ev_loss_bb == 0.0
    assert facts.actions[0].is_best is False


# --------------------------------------------------------------------------
# Task 6: robustness
# --------------------------------------------------------------------------


def test_decimal_and_uuid_inputs_are_coerced():
    row = copy.deepcopy(ROW_A)
    row["id"] = UUID(DECISION_ID)
    row["action_context"]["pot_bb"] = Decimal("7.30")
    row["action_context"]["equity"] = Decimal("0.541176")
    actions = copy.deepcopy(ACTIONS_A)
    for action in actions:
        action["frequency"] = Decimal(repr(action["frequency"]))
        action["ev_loss_bb"] = Decimal(repr(action["ev_loss_bb"]))
        action["ordinal"] = Decimal(action["ordinal"])
    actions[2]["amount_bb"] = Decimal("4.5")
    facts = facts_from_rows(row, actions)
    assert facts == EXPECTED_A
    assert isinstance(facts.decision_id, str)
    assert isinstance(facts.pot_bb, float)


def test_action_context_as_json_string():
    row = {**ROW_A, "action_context": json.dumps(ROW_A["action_context"])}
    assert _facts(row, ACTIONS_A) == EXPECTED_A


@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"), "7.3", None, [7.3]])
def test_non_numeric_context_values_become_none(bad):
    row = copy.deepcopy(ROW_A)
    row["action_context"]["pot_bb"] = bad
    row["action_context"]["equity"] = bad
    facts = facts_from_rows(row, copy.deepcopy(ACTIONS_A))
    assert facts.pot_bb is None
    assert facts.equity_pct is None
    assert facts.to_call_bb == 1.8


def test_missing_or_null_action_context_gives_none():
    row = {k: v for k, v in ROW_A.items() if k != "action_context"}
    facts = _facts(row, ACTIONS_A)
    assert (facts.pot_bb, facts.to_call_bb, facts.equity_pct) == (None, None, None)
    facts = _facts({**ROW_A, "action_context": None}, ACTIONS_A)
    assert facts.pot_bb is None


def test_shuffled_action_rows_are_sorted_by_ordinal():
    actions = copy.deepcopy(ACTIONS_A)
    random.Random(7).shuffle(actions)
    actions.reverse()
    assert facts_from_rows(copy.deepcopy(ROW_A), actions) == EXPECTED_A


def test_all_positive_losses_still_have_a_best():
    actions = copy.deepcopy(ACTIONS_A[:2])
    actions[0]["ev_loss_bb"] = 0.4
    actions[1]["ev_loss_bb"] = 0.05
    facts = facts_from_rows(copy.deepcopy(ROW_A), actions)
    assert [a.is_best for a in facts.actions] == [False, True]


def test_is_best_uses_raw_values_before_rounding():
    # 0.004 rounds to 0.0 like the best action's loss, but it is not the best.
    facts = _facts(ROW_TINY, ACTIONS_TINY)
    assert facts.actions[1].ev_loss_bb == 0.0
    assert [a.is_best for a in facts.actions] == [True, False]


def test_frequency_fallback_when_losses_absent():
    actions = copy.deepcopy(ACTIONS_A)
    for action in actions:
        action["ev_loss_bb"] = None
    facts = facts_from_rows(copy.deepcopy(ROW_A), actions)
    assert [a.is_best for a in facts.actions] == [False, True, False]


def test_missing_required_key_raises_key_error():
    row = {k: v for k, v in ROW_A.items() if k != "verdict"}
    with pytest.raises(KeyError):
        facts_from_rows(row, copy.deepcopy(ACTIONS_A))
    actions = copy.deepcopy(ACTIONS_A)
    del actions[0]["is_chosen"]
    with pytest.raises(KeyError):
        facts_from_rows(copy.deepcopy(ROW_A), actions)


# --------------------------------------------------------------------------
# Task 7: numbers()
# --------------------------------------------------------------------------


def test_numbers_for_fixture_a():
    assert _facts(ROW_A, ACTIONS_A).numbers() == [
        7.3, 1.8, 54.0,
        0.0, 2.0,
        58.0, 0.0,
        4.5, 42.0, 0.0,
    ]


def test_numbers_for_fixture_b_is_empty():
    assert _facts(ROW_B, ACTIONS_B).numbers() == []


def test_numbers_for_preflop_includes_tolerance():
    assert _facts(ROW_33, ACTIONS_33).numbers() == [0.31, 2.5, 100.0, 0.0, 0.0, 0.37]


@pytest.mark.parametrize("name", sorted(ALL_FIXTURES))
def test_numbers_never_contains_none(name):
    numbers = _facts(*ALL_FIXTURES[name]).numbers()
    assert all(isinstance(n, float) and math.isfinite(n) for n in numbers)
