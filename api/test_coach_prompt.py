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
import pathlib
import random
import re
from decimal import Decimal
from uuid import UUID

import pytest

from api.coach.facts import (
    ActionFact,
    DecisionFacts,
    facts_from_rows,
    format_number,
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
        # toFixed rounds the EXACT binary value, ties away from zero.
        (round_bb1, 0.15, 0.1),     # 0.1499999... in binary
        (round_bb1, 0.25, 0.3),     # an exact binary tie
        (round_bb1, 7.3, 7.3),
        (round_bb2, 0.15, 0.15),
        (round_bb2, 0.005, 0.01),
        (round_bb2, 0.125, 0.13),   # exact tie: f"{0.125:.2f}" would say 0.12
        (round_bb2, 0.205, 0.2),    # 0.2049999...: Decimal half-up said 0.21
        (round_bb2, 1.295, 1.29),
        (round_bb2, 0.367, 0.37),
        (round_bb2, 0.314, 0.31),
        (round_pct, 54.1176, 54.1),
        (round_pct, 0.05, 0.1),
        (round_pct, 99.96, 100.0),
        (round_pct, 44.705882, 44.7),
        (round_pct, 31.45, 31.5),
    ],
)
def test_rounding_helpers_reproduce_the_review_ui(fn, value, expected):
    result = fn(value)
    assert result == expected
    assert isinstance(result, float)


# The review UI's own renderings, produced by running the real TypeScript
# formatters (lib/play/history.ts formatEvLossBb / formatFrequency, and
# HandSummary.tsx's bbText, which is not exported, so the generator inlines its
# one-line body; its source is pinned below). Regenerate after any formatter
# change with a tsx script that imports those functions and prints
#   formatEvLossBb(v), `${Number(v.toFixed(2))}bb`   for "ev_loss"
#   `${Number(v.toFixed(1))}bb`                       for "bb1"
#   formatFrequency(v)                                for "frequency"/"u8_frequency"
# for the inputs below (run from the repo root with `npx tsx <script>.ts`).
# The api CI job has no Node, so the strings are committed, following the
# *_matches_typescript.py pattern of checking Python against TS without Node.
UI_FORMAT_FIXTURE = {
    "ev_loss": [  # [value, formatEvLossBb(value), bbText(value, 2)]
        (0, '0.00bb', '0bb'),
        (0.005, '−0.01bb', '0.01bb'),
        (0.015, '−0.01bb', '0.01bb'),
        (0.05, '−0.05bb', '0.05bb'),
        (0.1, '−0.10bb', '0.1bb'),
        (0.125, '−0.13bb', '0.13bb'),
        (0.145, '−0.14bb', '0.14bb'),
        (0.15, '−0.15bb', '0.15bb'),
        (0.205, '−0.20bb', '0.2bb'),
        (0.25, '−0.25bb', '0.25bb'),
        (0.35, '−0.35bb', '0.35bb'),
        (0.367, '−0.37bb', '0.37bb'),
        (0.375, '−0.38bb', '0.38bb'),
        (0.6, '−0.60bb', '0.6bb'),
        (0.625, '−0.63bb', '0.63bb'),
        (0.75, '−0.75bb', '0.75bb'),
        (0.819, '−0.82bb', '0.82bb'),
        (1.005, '−1.00bb', '1bb'),
        (1.295, '−1.29bb', '1.29bb'),
        (2, '−2.00bb', '2bb'),
        (2.675, '−2.67bb', '2.67bb'),
        (12.75, '−12.75bb', '12.75bb'),
    ],
    "bb1": [  # [value, bbText(value, 1)]
        (0.05, '0.1bb'),
        (0.15, '0.1bb'),
        (0.25, '0.3bb'),
        (0.35, '0.3bb'),
        (0.45, '0.5bb'),
        (1.05, '1.1bb'),
        (1.8, '1.8bb'),
        (2.45, '2.5bb'),
        (4.5, '4.5bb'),
        (7.3, '7.3bb'),
        (20.9, '20.9bb'),
        (69.8, '69.8bb'),
        (89.7, '89.7bb'),
    ],
    "frequency": [  # [value, formatFrequency(value)]; <= 1 is a fraction
        (0, '0%'),
        (0.0005, '0.1%'),
        (0.005, '0.5%'),
        (0.125, '12.5%'),
        (0.145, '14.5%'),
        (0.205, '20.5%'),
        (0.31, '31%'),
        (0.3145, '31.5%'),
        (0.541176, '54.1%'),
        (0.9995, '100%'),
        (0.99949, '99.9%'),
        (1, '100%'),
        (14.5, '14.5%'),
        (31.45, '31.5%'),
        (54.1176, '54.1%'),
        (99.96, '100%'),
    ],
    # formatFrequency(round(k / 255, 8)) for k = 0..255: every stored frequency.
    "u8_frequency": [
        '0%', '0.4%', '0.8%', '1.2%', '1.6%', '2%', '2.4%', '2.7%',
        '3.1%', '3.5%', '3.9%', '4.3%', '4.7%', '5.1%', '5.5%', '5.9%',
        '6.3%', '6.7%', '7.1%', '7.5%', '7.8%', '8.2%', '8.6%', '9%',
        '9.4%', '9.8%', '10.2%', '10.6%', '11%', '11.4%', '11.8%', '12.2%',
        '12.5%', '12.9%', '13.3%', '13.7%', '14.1%', '14.5%', '14.9%', '15.3%',
        '15.7%', '16.1%', '16.5%', '16.9%', '17.3%', '17.6%', '18%', '18.4%',
        '18.8%', '19.2%', '19.6%', '20%', '20.4%', '20.8%', '21.2%', '21.6%',
        '22%', '22.4%', '22.7%', '23.1%', '23.5%', '23.9%', '24.3%', '24.7%',
        '25.1%', '25.5%', '25.9%', '26.3%', '26.7%', '27.1%', '27.5%', '27.8%',
        '28.2%', '28.6%', '29%', '29.4%', '29.8%', '30.2%', '30.6%', '31%',
        '31.4%', '31.8%', '32.2%', '32.5%', '32.9%', '33.3%', '33.7%', '34.1%',
        '34.5%', '34.9%', '35.3%', '35.7%', '36.1%', '36.5%', '36.9%', '37.3%',
        '37.6%', '38%', '38.4%', '38.8%', '39.2%', '39.6%', '40%', '40.4%',
        '40.8%', '41.2%', '41.6%', '42%', '42.4%', '42.7%', '43.1%', '43.5%',
        '43.9%', '44.3%', '44.7%', '45.1%', '45.5%', '45.9%', '46.3%', '46.7%',
        '47.1%', '47.5%', '47.8%', '48.2%', '48.6%', '49%', '49.4%', '49.8%',
        '50.2%', '50.6%', '51%', '51.4%', '51.8%', '52.2%', '52.5%', '52.9%',
        '53.3%', '53.7%', '54.1%', '54.5%', '54.9%', '55.3%', '55.7%', '56.1%',
        '56.5%', '56.9%', '57.3%', '57.6%', '58%', '58.4%', '58.8%', '59.2%',
        '59.6%', '60%', '60.4%', '60.8%', '61.2%', '61.6%', '62%', '62.4%',
        '62.7%', '63.1%', '63.5%', '63.9%', '64.3%', '64.7%', '65.1%', '65.5%',
        '65.9%', '66.3%', '66.7%', '67.1%', '67.5%', '67.8%', '68.2%', '68.6%',
        '69%', '69.4%', '69.8%', '70.2%', '70.6%', '71%', '71.4%', '71.8%',
        '72.2%', '72.5%', '72.9%', '73.3%', '73.7%', '74.1%', '74.5%', '74.9%',
        '75.3%', '75.7%', '76.1%', '76.5%', '76.9%', '77.3%', '77.6%', '78%',
        '78.4%', '78.8%', '79.2%', '79.6%', '80%', '80.4%', '80.8%', '81.2%',
        '81.6%', '82%', '82.4%', '82.7%', '83.1%', '83.5%', '83.9%', '84.3%',
        '84.7%', '85.1%', '85.5%', '85.9%', '86.3%', '86.7%', '87.1%', '87.5%',
        '87.8%', '88.2%', '88.6%', '89%', '89.4%', '89.8%', '90.2%', '90.6%',
        '91%', '91.4%', '91.8%', '92.2%', '92.5%', '92.9%', '93.3%', '93.7%',
        '94.1%', '94.5%', '94.9%', '95.3%', '95.7%', '96.1%', '96.5%', '96.9%',
        '97.3%', '97.6%', '98%', '98.4%', '98.8%', '99.2%', '99.6%', '100%',
    ],
}

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _ui_number(text: str) -> str:
    """'−0.20bb' -> '0.2', '58.4%' -> '58.4': the number as the UI means it."""
    stripped = text.replace("\u2212", "").replace("bb", "").replace("%", "")
    return format_number(float(stripped))


@pytest.mark.parametrize("value, review, summary", UI_FORMAT_FIXTURE["ev_loss"])
def test_ev_loss_matches_typescript(value, review, summary):
    rounded = round_bb2(value)
    assert f"{format_number(rounded)}bb" == summary
    assert format_number(rounded) == _ui_number(review)


@pytest.mark.parametrize("value, summary", UI_FORMAT_FIXTURE["bb1"])
def test_bb1_matches_typescript(value, summary):
    assert f"{format_number(round_bb1(value))}bb" == summary


@pytest.mark.parametrize("value, review", UI_FORMAT_FIXTURE["frequency"])
def test_frequency_matches_typescript(value, review):
    percent = value * 100 if value <= 1 else value
    assert f"{format_number(round_pct(percent))}%" == review


def test_every_stored_u8_frequency_matches_typescript():
    for k, review in enumerate(UI_FORMAT_FIXTURE["u8_frequency"]):
        fraction = round(k / 255, 8)  # as api/play_solver.py stores it
        assert f"{format_number(round_pct(fraction * 100))}%" == review, k


def test_typescript_formatters_are_still_the_ones_the_fixture_captured():
    history = (REPO_ROOT / "lib" / "play" / "history.ts").read_text()
    assert "const rounded = Math.round(percentage * 10) / 10;" in history
    assert "rounded.toFixed(0) : rounded.toFixed(1)" in history
    assert "Math.abs(value).toFixed(2)" in history
    summary = (REPO_ROOT / "components" / "play" / "HandSummary.tsx").read_text()
    assert "`${Number(value.toFixed(decimals))}bb`" in summary
    assert "bbText(decision.potBb, 1)" in summary
    assert "bbText(decision.toCallBb, 1)" in summary
    assert "bbText(action.evLossBb)" in summary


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
    equity_pct=54.1,
    ev_tolerance_bb=None,
    verdict="correct",
    grading_source="solver",
    alternatives_complete=True,
    actions=(
        ActionFact("Fold", "fold", None, 0.0, 2.0, False, False),
        ActionFact("Call", "call", None, 58.4, 0.0, True, True),
        ActionFact("Raise to 4.5bb", "raise", 4.5, 41.6, 0.0, False, True),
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


def test_preflop_frequencies_are_not_facts():
    # A best response's 100/0 split is an artifact, not a mix; the prompt
    # never shows it, so it must not be citable either.
    facts = _facts(ROW_33, ACTIONS_33)
    assert [a.freq_pct for a in facts.actions] == [None, None]
    assert [a.is_best for a in facts.actions] == [True, False]


def test_preflop_never_has_pot_to_call_or_equity_even_if_stored():
    row = copy.deepcopy(ROW_33)
    row["action_context"].update(pot_bb=4.0, to_call_bb=1.5, equity=0.5)
    facts = facts_from_rows(row, copy.deepcopy(ACTIONS_33))
    assert (facts.pot_bb, facts.to_call_bb, facts.equity_pct) == (None, None, None)


def test_amount_is_a_fact_only_for_sizing_actions():
    # The BB preflop pack stores Call with amount_bb 1.5, but its label is
    # just "Call", so the amount is never shown and must not be citable.
    row = {**ROW_33, "position": "BB"}
    actions = [
        _action("c", 0, "Call", "call", 1.5, 1.0, 0.0, True),
        _action("f", 1, "Fold", "fold", None, 0.0, 0.463, False),
    ]
    facts = _facts(row, actions)
    assert facts.actions[0].amount_bb is None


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
    # Best options render as "best", so their 0 loss is not a cited number.
    assert _facts(ROW_A, ACTIONS_A).numbers() == [
        7.3, 1.8, 54.1,
        0.0, 2.0,
        58.4,
        4.5, 41.6,
    ]


def test_numbers_for_fixture_b_is_empty():
    assert _facts(ROW_B, ACTIONS_B).numbers() == []


def test_numbers_for_preflop_includes_tolerance_but_no_frequency():
    assert _facts(ROW_33, ACTIONS_33).numbers() == [0.31, 2.5, 0.37]


def test_numbers_skip_nothing_to_call_and_rounded_zero_losses():
    assert 0.0 not in _facts(ROW_MONO_RIVER, ACTIONS_MONO_RIVER).numbers()
    assert _facts(ROW_TINY, ACTIONS_TINY).numbers() == [0.28, 2.5]  # SE 0.285 is 0.28499... in binary: toFixed(2) says 0.28


def test_numbers_cover_only_the_chosen_action_when_alternatives_incomplete():
    row = {**ROW_RIVER, "alternatives_complete": False}
    facts = _facts(row, ACTIONS_RIVER)
    assert facts.numbers() == [69.8, 20.9, 23.1, 44.7, 0.15]


@pytest.mark.parametrize("name", sorted(ALL_FIXTURES))
def test_numbers_never_contains_none(name):
    numbers = _facts(*ALL_FIXTURES[name]).numbers()
    assert all(isinstance(n, float) and math.isfinite(n) for n in numbers)


# ==========================================================================
# Prompt builder (api/coach/prompt.py)
# ==========================================================================

from api.coach.prompt import (  # noqa: E402
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_messages,
    generation_params,
)
from api.coach import prompt as prompt_module  # noqa: E402


def _user(name, mode="review"):
    return build_messages(_facts(*ALL_FIXTURES[name]), mode)[1]["content"]


# --------------------------------------------------------------------------
# Task 8: SYSTEM_PROMPT stability (the engine's prefix cache depends on it)
# --------------------------------------------------------------------------

# Change both together: any edit to SYSTEM_PROMPT, the user-message format or
# generation_params must bump PROMPT_VERSION, then re-pin this hash.
SYSTEM_PROMPT_SHA256 = "d55f3739d1a7d8afa6a33ba4a3f2374cc1135d90d47b2ae4e0432be743ca994d"


def test_system_prompt_is_pinned_to_prompt_version():
    assert PROMPT_VERSION == "coach-prompt:v4"
    assert hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest() == SYSTEM_PROMPT_SHA256


def test_system_prompt_is_plain_ascii_without_placeholders():
    assert SYSTEM_PROMPT.isascii()
    assert "{" not in SYSTEM_PROMPT and "}" not in SYSTEM_PROMPT
    assert SYSTEM_PROMPT == SYSTEM_PROMPT.rstrip()
    assert all(line == line.rstrip() for line in SYSTEM_PROMPT.splitlines())


def test_system_message_is_identical_across_modes_and_facts():
    systems = {
        json.dumps(build_messages(_facts(*ALL_FIXTURES[name]), mode)[0])
        for name in ("A", "B")
        for mode in ("live", "review")
    }
    assert systems == {json.dumps({"role": "system", "content": SYSTEM_PROMPT})}


def test_build_messages_shape_and_bad_mode():
    messages = build_messages(_facts(ROW_A, ACTIONS_A), "live")
    assert [m["role"] for m in messages] == ["system", "user"]
    with pytest.raises(ValueError):
        build_messages(_facts(ROW_A, ACTIONS_A), "chat")


# --------------------------------------------------------------------------
# Task 9: goldens
# --------------------------------------------------------------------------

GOLDEN_A_LIVE = """Decision facts
Street: flop
Board: Kd 7h 2s (unpaired, rainbow, disconnected)
Position: big blind
Hand: one pair
Pot: 7.3bb
To call: 1.8bb
Your equity: 54.1%
Graded by: solver
Your action: Call
Verdict: Correct
Why: Call is one of the solver's best options here; it saves 2bb compared with Fold.
Options:
- Fold: solver frequency 0%, costs 2bb
- Call: solver frequency 58.4%, best (your action)
- Raise to 4.5bb: solver frequency 41.6%, best

In one or two short sentences, tell the player that they called, that this was correct, and the reason in the Why line. Add no other reason."""

GOLDEN_B_REVIEW = """Decision facts
Street: preflop
Position: button
Hand: AKs
Your action: Raise
Verdict: Not graded
Why: This decision has no solver grade, so its EV is unknown.
EV: unknown. Do not mention EV, big blinds lost or which option the solver prefers.
Options: only your action was recorded.

In no more than four sentences, tell the player that they raised, that this was not graded, and the reason in the Why line. Do not name any other option. Add no other reason."""

GOLDEN_C_REVIEW = """Decision facts
Street: flop
Board: Kd 7h 2s
Position: button
Your action: Bet to 3.3bb
Verdict: Not graded
Why: This decision has no solver grade, so its EV is unknown.
EV: unknown. Do not mention EV, big blinds lost or which option the solver prefers.
Options: only your action was recorded.

In no more than four sentences, tell the player that they bet 3.3bb, that this was not graded, and the reason in the Why line. Do not name any other option. Add no other reason."""


def test_golden_a_live():
    assert _user("A", "live") == GOLDEN_A_LIVE


def test_golden_b_review():
    assert _user("B", "review") == GOLDEN_B_REVIEW


def test_golden_c_review():
    content = _user("C", "review")
    assert content == GOLDEN_C_REVIEW
    assert "0.35" not in content and "31" not in content


def test_build_messages_is_pure():
    facts = _facts(ROW_A, ACTIONS_A)
    assert build_messages(facts, "review") == build_messages(facts, "review")


def test_review_mode_only_changes_the_final_instruction():
    live = _user("A", "live").splitlines()
    review = _user("A", "review").splitlines()
    assert live[:-1] == review[:-1]
    assert review[-1] == (
        "In no more than four sentences, tell the player that they called, that this was "
        "correct, and the reason in the Why line. Add no other reason."
    )


# --------------------------------------------------------------------------
# #78: the final instruction names the best option only when EV says so
# --------------------------------------------------------------------------


def _instruction(facts, mode="review"):
    return build_messages(facts, mode)[1]["content"].splitlines()[-1]


@pytest.mark.parametrize("mode, start", [
    ("live", "In one or two short sentences, "),
    ("review", "In no more than four sentences, "),
])
def test_non_best_action_names_the_solvers_best_option(mode, start):
    assert _instruction(_facts(ROW_RIVER, ACTIONS_RIVER), mode) == (
        f"{start}tell the player that they folded, that this was acceptable, and the "
        "reason in the Why line, then that the solver's best option was Call. Add no other reason."
    )


def test_tied_best_options_are_all_named():
    actions = [{**a, "is_chosen": a["action_code"] == "F"} for a in ACTIONS_A]
    row = {**ROW_A, "verdict": "blunder"}
    assert _instruction(_facts(row, actions)).endswith(
        "then that the solver's best options were Call and Raise to 4.5bb. Add no other reason."
    )


def test_preflop_fold_blunder_names_the_call_it_should_be_compared_with():
    """#61 preflop-06: the model called the player's Fold "the best"."""
    row = {**ROW_33, "position": "BB", "hand_class": "A7o", "verdict": "blunder",
           "action_context": {**ROW_33["action_context"], "notation": "A7o",
                              "facing_action": "raise", "available_action_codes": ["c", "f"],
                              "ev_standard_error_bb": 0.43}}
    actions = [
        _action("c", 0, "Call", "call", None, 1.0, 0.0, False),
        _action("f", 1, "Fold", "fold", None, 0.0, 1.62, True),
    ]
    assert _instruction(_facts(row, actions)).endswith(
        "then that the solver's best option was Call. Add no other reason."
    )


@pytest.mark.parametrize("mode", ["live", "review"])
def test_best_action_does_not_name_another_option(mode):
    instruction = _instruction(_facts(ROW_A, ACTIONS_A), mode)
    assert instruction.endswith("and the reason in the Why line. Add no other reason.")
    assert "Fold" not in instruction and "Raise" not in instruction


@pytest.mark.parametrize("mode", ["live", "review"])
@pytest.mark.parametrize("row, actions", [
    (ROW_B, ACTIONS_B),
    (ROW_C, ACTIONS_C),
    (ROW_UNGRADED, ACTIONS_UNGRADED),
    ({**ROW_B, "verdict": "correct", "alternatives_complete": True, "board_texture": "preflop"}, [
        _action("r", 0, "Raise to 2.5bb", "raise", 2.5, 1.0, 0.0, True),
        _action("f", 1, "Fold", "fold", None, 0.0, 2.07, False),
    ]),
    ({**ROW_RIVER, "alternatives_complete": False}, ACTIONS_RIVER),
], ids=["legacy-preflop", "legacy-flop", "ungraded", "reference-correct", "incomplete-options"])
def test_no_comparison_when_the_best_option_is_unknown(row, actions, mode):
    instruction = _instruction(_facts(row, actions), mode)
    assert instruction.endswith("Do not name any other option. Add no other reason.")
    for banned in ("best", "better", "prefer", "solver"):
        assert banned not in instruction.lower(), (banned, instruction)


@pytest.mark.parametrize("mode", ["live", "review"])
def test_nothing_says_marked_best(mode):
    assert "marked" not in SYSTEM_PROMPT
    for facts in _numbers_fixtures():
        assert "marked" not in build_messages(facts, mode)[1]["content"]


# --------------------------------------------------------------------------
# Task 10: nothing unknown is ever rendered
# --------------------------------------------------------------------------

ALL_NONE_FACTS = DecisionFacts(
    decision_id="d", street="turn", board=(), hand_class=None,
    board_texture=None, position="BB", pot_bb=None, to_call_bb=None,
    equity_pct=None, ev_tolerance_bb=None, verdict="correct",
    grading_source="solver", alternatives_complete=True,
    actions=(ActionFact("Call", "call", None, None, None, True, False),),
)


def _all_facts():
    return [_facts(*fixture) for fixture in ALL_FIXTURES.values()] + [ALL_NONE_FACTS]


@pytest.mark.parametrize("mode", ["live", "review"])
@pytest.mark.parametrize("index", range(len(ALL_FIXTURES) + 1))
def test_no_none_null_nan_or_braces_rendered(index, mode):
    content = build_messages(_all_facts()[index], mode)[1]["content"]
    lowered = content.lower()
    for bad in ("none", "null", "nan", "{", "}"):
        assert bad not in lowered, (bad, content)


def test_all_none_facts_render_minimal_message():
    content = build_messages(ALL_NONE_FACTS, "live")[1]["content"]
    assert content.splitlines()[:5] == [
        "Decision facts",
        "Street: turn",
        "Position: big blind",
        "Graded by: solver",
        "Your action: Call",
    ]
    assert "Pot:" not in content and "Equity:" not in content
    assert "- Call (your action)" in content


def test_no_chosen_action_is_not_recorded():
    facts = dataclasses.replace(
        _facts(ROW_A, ACTIONS_A),
        actions=tuple(dataclasses.replace(a, is_chosen=False)
                      for a in _facts(ROW_A, ACTIONS_A).actions),
    )
    content = build_messages(facts, "review")[1]["content"]
    assert "Your action: not recorded" in content
    assert "(your action)" not in content


# --------------------------------------------------------------------------
# Task 11: EV-unknown guard
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["live", "review"])
@pytest.mark.parametrize("name", EV_UNKNOWN_FIXTURES)
def test_ev_unknown_never_cites_ev(name, mode):
    content = _user(name, mode)
    assert "EV: unknown" in content
    for banned in ("costs", "best", "solver frequency", "%"):
        assert banned not in content, (banned, content)


def test_ev_unknown_complete_options_are_labels_only():
    content = _user("ungraded")
    assert "Options:\n- Check (your action)\n- Bet to 3.3bb\n" in content
    assert "Graded by" not in content


def test_reference_with_real_verdict():
    row = {**ROW_B, "verdict": "correct", "alternatives_complete": True,
           "board_texture": "preflop"}
    actions = [
        _action("r", 0, "Raise to 2.5bb", "raise", 2.5, 1.0, 0.0, True),
        _action("f", 1, "Fold", "fold", None, 0.0, 2.07, False),
    ]
    content = build_messages(_facts(row, actions), "review")[1]["content"]
    assert "Graded by: reference ranges (approximate)" in content
    assert "Verdict: Correct" in content
    assert ("Why: Graded against reference ranges, which are approximations; "
            "there is no EV for this decision.") in content
    assert "EV: unknown" in content
    assert "2.07" not in content and "best" not in content


# --------------------------------------------------------------------------
# Task 12: numbers() is exactly what the message shows (stand-in for #56)
# --------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _rendered_numbers(facts, mode):
    lines = build_messages(facts, mode)[1]["content"].splitlines()[:-1]
    found = set()
    for line in lines:
        if line.startswith("Hand: "):
            continue
        if line.startswith("Board: "):
            for card in facts.board:
                line = line.replace(card, "")
        found.update(float(match) for match in _NUMBER.findall(line))
    return found


EXTRA_FIXTURES = [
    ({**ROW_RIVER, "alternatives_complete": False}, ACTIONS_RIVER),
    ({**ROW_RIVER, "alternatives_complete": False, "verdict": "correct"},
     [{**ACTIONS_RIVER[0], "ev_loss_bb": 0.1}]),
    ({**ROW_33, "position": "BB"}, [
        _action("c", 0, "Call", "call", 1.5, 1.0, 0.0, True),
        _action("f", 1, "Fold", "fold", None, 0.0, 0.463, False),
    ]),
    _preflop_btn("AKs", 0.0, 2.07, 0.368, "correct", chosen="r"),
    # #83 N5: a best raise whose Fold cost is inside the margin of error.
    _preflop_btn("A5s", 0.0, 0.05, 0.39, "correct", chosen="r"),
]


def _numbers_fixtures():
    return _all_facts() + [_facts(row, actions) for row, actions in EXTRA_FIXTURES]


@pytest.mark.parametrize("mode", ["live", "review"])
@pytest.mark.parametrize("index", range(len(ALL_FIXTURES) + 1 + len(EXTRA_FIXTURES)))
def test_numbers_equal_exactly_the_rendered_numbers(index, mode):
    facts = _numbers_fixtures()[index]
    assert set(facts.numbers()) == _rendered_numbers(facts, mode)


# --------------------------------------------------------------------------
# Task 13: why-sentences
# --------------------------------------------------------------------------


def _why(name):
    return next(line for line in _user(name).splitlines() if line.startswith("Why: "))


def test_why_preflop_correct_inside_margin():
    assert _why("32o") == (
        "Why: It costs 0.05bb against the best option, inside the solver's "
        "margin of error (0.48bb), so it counts as correct."
    )


def test_why_preflop_correct_over_margin():
    # #83: v3 said "too small to count as a mistake"; the model copied
    # "mistake" and grounding rejected it as contradicting "Correct".
    assert _why("33") == (
        "Why: It costs 0.37bb against the best option, but after the solver's "
        "margin of error (0.31bb) it is close enough to count as correct."
    )


def test_why_postflop_acceptable():
    why = _why("river")
    assert why == (
        "Why: The solver also plays this 44.7% of the time here, and it costs "
        "0.15bb against the best option."
    )


def test_why_postflop_correct_with_small_loss():
    row = {**ROW_RIVER, "verdict": "correct"}
    actions = copy.deepcopy(ACTIONS_RIVER)
    actions[0]["ev_loss_bb"] = 0.1
    content = build_messages(_facts(row, actions), "live")[1]["content"]
    assert ("Why: It costs only 0.1bb against the best option, small enough "
            "to count as correct.") in content


def test_why_postflop_inaccuracy_names_loss():
    assert _why("mono_river") == "Why: It costs 0.6bb against the best option."


def test_why_preflop_inaccuracy_mentions_tolerance():
    assert _why("A5s") == (
        "Why: It costs 0.82bb against the best option, even after the "
        "solver's margin of error (0.3bb)."  # SE 0.305 -> toFixed(2) "0.30"
    )


def test_why_chosen_is_sole_best():
    row, actions = _preflop_btn("AKs", 0.0, 2.07, 0.368, "correct", chosen="r")
    content = build_messages(_facts(row, actions), "review")[1]["content"]
    assert "Why: Raise to 2.5bb is the solver's best option here; it saves 2.07bb compared with Fold." in content


def test_loss_that_rounds_to_zero_says_almost_nothing():
    content = _user("tiny")
    assert ("Why: It costs almost nothing against the best option, inside the "
            "solver's margin of error (0.28bb), so it counts as correct.") in content
    assert "- Fold: costs almost nothing (your action)" in content
    assert not re.search(r"(?<![\d.])0bb", content)


# --------------------------------------------------------------------------
# Task 14: rendering details
# --------------------------------------------------------------------------


def test_preflop_options_have_no_frequencies():
    content = _user("33")
    assert "Options:\n- Raise to 2.5bb: best\n- Fold: costs 0.37bb (your action)\n" in content
    assert "frequency" not in content and "%" not in content


def test_preflop_texture_never_rendered():
    content = _user("33")
    assert "Board:" not in content and "preflop)" not in content


def test_river_monotone_reads_flush_possible():
    content = _user("mono_river")
    assert "Board: Kd 7h 2s 8d 6d (unpaired, flush possible, disconnected)" in content
    assert "monotone" not in content


def test_flop_monotone_stays_monotone():
    row = {**ROW_A, "board_cards": ["Kd", "7d", "2d"],
           "board_texture": "unpaired_monotone_disconnected"}
    content = build_messages(_facts(row, ACTIONS_A), "live")[1]["content"]
    assert "Board: Kd 7d 2d (unpaired, monotone, disconnected)" in content


def test_trips_texture_words():
    row = {**ROW_A, "board_cards": ["Kd", "Kh", "Ks"],
           "board_texture": "trips_rainbow_connected"}
    content = build_messages(_facts(row, ACTIONS_A), "live")[1]["content"]
    assert "Board: Kd Kh Ks (trips on board, rainbow, connected)" in content


@pytest.mark.parametrize("texture", ["unpaired_rainbow", "wet_rainbow_connected",
                                     "unpaired_rainbow_connected_extra", ""])
def test_unknown_texture_is_omitted(texture):
    row = {**ROW_A, "board_texture": texture}
    content = build_messages(_facts(row, ACTIONS_A), "live")[1]["content"]
    assert "Board: Kd 7h 2s\n" in content


def test_margin_of_error_line_whenever_tolerance_is_known():
    content = _user("33")
    assert "\nSolver margin of error: 0.31bb\nGraded by: solver\n" in content
    row, actions = _preflop_btn("AKs", 0.0, 2.07, 0.368, "correct", chosen="r")
    assert "Solver margin of error: 0.37bb" in build_messages(
        _facts(row, actions), "live")[1]["content"]
    assert "margin of error" not in _user("A")


def test_incomplete_alternatives_still_show_the_chosen_action_facts():
    row = {**ROW_RIVER, "alternatives_complete": False}
    content = build_messages(_facts(row, ACTIONS_RIVER), "review")[1]["content"]
    assert ("Options: only your action was recorded.\n"
            "- Fold: solver frequency 44.7%, costs 0.15bb (your action)\n") in content
    assert "Call" not in content and "89.7" not in content


def test_nothing_to_call():
    assert "To call: nothing, no bet to face" in _user("mono_river")


@pytest.mark.parametrize(
    "code, kind, amount, expected",
    [
        ("B33", "bet", 3.3, "Bet to 3.3bb"),
        ("R25", "raise", None, "Raise"),
        ("A897", "all_in", 89.7, "All In to 89.7bb"),
        ("X", "check", None, "Check"),
        ("F", "fold", None, "Fold"),
        ("c", "call", None, "Call"),
    ],
)
def test_raw_code_labels_are_humanised(code, kind, amount, expected):
    content = build_messages(
        _facts(ROW_C, [_action(code, 0, code, kind, amount, None, None, True)]),
        "review",
    )[1]["content"]
    assert f"Your action: {expected}\n" in content


def test_real_labels_are_not_rewritten():
    assert "- Raise to 4.5bb: solver frequency 41.6%, best" in _user("A")


# --------------------------------------------------------------------------
# Task 15: generation_params
# --------------------------------------------------------------------------


def test_generation_params_keys_match_engine_client():
    for mode in ("live", "review"):
        assert set(generation_params(mode)) == {"max_tokens", "temperature", "stop", "seed"}


def test_generation_params_values():
    live = generation_params("live")
    review = generation_params("review")
    # #78: live was 50; 15 of 90 #61 live replies hit it.
    assert live["max_tokens"] == 64 and review["max_tokens"] == 120
    assert live["temperature"] == review["temperature"] == 0.2
    assert live["stop"] == ["\n\n", "<|im_end|>", "<|im_start|>", "Decision facts"]
    assert len(live["stop"]) <= 16
    assert live["seed"] == 0


def test_generation_params_retry_changes_seed():
    assert generation_params("live", attempt=1)["seed"] == 1
    assert generation_params("review", attempt=2)["seed"] == 2


def test_generation_params_rejects_bad_input():
    with pytest.raises(ValueError):
        generation_params("chat")
    with pytest.raises(ValueError):
        generation_params("live", attempt=-1)


def test_generation_params_returns_fresh_lists():
    generation_params("live")["stop"].append("x")
    assert "x" not in generation_params("live")["stop"]


# --------------------------------------------------------------------------
# #81: prompt v3, the player's action opens the instruction, and a best
# action gets a concrete, fact-based reason instead of room to pad
# --------------------------------------------------------------------------


@pytest.mark.parametrize("kind, label, amount, expected", [
    ("check", "Check", None, "checked"),
    ("fold", "Fold", None, "folded"),
    ("call", "Call", None, "called"),
    ("bet", "Bet to 3.6bb", 3.6, "bet 3.6bb"),
    ("bet", "B33", 3.3, "bet 3.3bb"),
    ("raise", "Raise to 4.5bb", 4.5, "raised to 4.5bb"),
    ("raise", "R25", None, "raised"),
    ("all_in", "All In to 89.7bb", 89.7, "went all in for 89.7bb"),
    ("all_in", "All In", None, "went all in"),
])
def test_past_tense_of_the_players_action(kind, label, amount, expected):
    action = ActionFact(label=label, kind=kind, amount_bb=amount, freq_pct=None,
                        ev_loss_bb=None, is_chosen=True, is_best=False)
    assert prompt_module._past(action) == expected


@pytest.mark.parametrize("mode", ["live", "review"])
@pytest.mark.parametrize("name, past, verdict", [
    ("A", "called", "correct"), ("B", "raised", "not graded"), ("C", "bet 3.3bb", "not graded"),
    ("ungraded", "checked", "not graded"), ("33", "folded", "correct"),
    ("A5s", "folded", "an inaccuracy"), ("river", "folded", "acceptable"),
    ("mono_river", "checked", "an inaccuracy"),
])
def test_instruction_starts_with_the_players_action_and_verdict(name, past, verdict, mode):
    instruction = _instruction(_facts(*ALL_FIXTURES[name]), mode)
    length = "In one or two short sentences" if mode == "live" else "In no more than four sentences"
    assert instruction.startswith(
        f"{length}, tell the player that they {past}, that this was {verdict}, "
        "and the reason in the Why line"
    )


def test_blunder_reads_as_a_blunder():
    row = {**ROW_RIVER, "verdict": "blunder"}
    assert "that this was a blunder," in _instruction(_facts(row, ACTIONS_RIVER))


def test_a_bet_that_was_not_best_is_named_before_the_check():
    """#78: "You checked the board" when the player bet, after "best option was Check, not Bet"."""
    facts = _facts(ROW_MONO_RIVER, [
        _action("X", 0, "Check", "check", None, 0.9, 0.0, False),
        _action("B60", 1, "Bet to 6bb", "bet", 6.0, 0.1, 0.6, True),
    ])
    instruction = _instruction(facts, "live")
    assert instruction.startswith("In one or two short sentences, tell the player that they bet 6bb, ")
    assert instruction.index("bet 6bb") < instruction.index("Check")
    assert instruction.endswith("then that the solver's best option was Check. Add no other reason.")
    assert "not Bet" not in instruction


@pytest.mark.parametrize("mode", ["live", "review"])
def test_best_action_why_line_gives_the_next_option_and_its_cost(mode):
    content = _user("A", mode)
    assert "Why: Call is one of the solver's best options here; it saves 2bb compared with Fold." in content
    assert _instruction(_facts(ROW_A, ACTIONS_A), mode).endswith(
        "and the reason in the Why line. Add no other reason."
    )


def test_best_action_why_names_the_cheapest_non_best_option():
    actions = [
        _action("X", 0, "Check", "check", None, 0.6, 0.0, True),
        _action("B33", 1, "Bet to 3.3bb", "bet", 3.3, 0.3, 0.25, False),
        _action("B75", 2, "Bet to 7.5bb", "bet", 7.5, 0.1, 0.05, False),
    ]
    row = {**ROW_UNGRADED, "verdict": "correct", "grading_source": "solver"}
    assert _why_line(_facts(row, actions)) == (
        "Why: Check is the solver's best option here; it saves 0.05bb compared with Bet to 7.5bb."
    )


def test_preflop_best_raise_why_names_the_fold_cost():
    row, actions = _preflop_btn("A7o", 0.0, 2.07, 0.3, "correct", chosen="r")
    assert _why_line(_facts(row, actions)) == (
        "Why: Raise to 2.5bb is the solver's best option here; it saves 2.07bb compared with Fold."
    )


def test_best_action_when_every_option_is_best_names_no_other():
    actions = [
        _action("X", 0, "Check", "check", None, 0.5, 0.0, True),
        _action("B33", 1, "Bet to 3.3bb", "bet", 3.3, 0.5, 0.0, False),
    ]
    row = {**ROW_UNGRADED, "verdict": "correct", "grading_source": "solver"}
    assert _why_line(_facts(row, actions)) == "Why: Check is one of the solver's best options here."


def test_best_action_next_option_that_rounds_to_zero_costs_almost_nothing():
    # Without a margin of error (postflop); preflop it is inside the margin (#83 N5).
    actions = [
        _action("X", 0, "Check", "check", None, 0.6, 0.0, True),
        _action("B33", 1, "Bet to 3.3bb", "bet", 3.3, 0.4, 0.004, False),
    ]
    row = {**ROW_UNGRADED, "verdict": "correct", "grading_source": "solver"}
    assert _why_line(_facts(row, actions)) == (
        "Why: Check is the solver's best option here; it saves almost nothing compared with "
        "Bet to 3.3bb."
    )


@pytest.mark.parametrize("mode", ["live", "review"])
def test_unknown_ev_instruction_names_the_action_and_compares_nothing(mode):
    length = "In one or two short sentences" if mode == "live" else "In no more than four sentences"
    assert _instruction(_facts(ROW_C, ACTIONS_C), mode) == (
        f"{length}, tell the player that they bet 3.3bb, that this was not graded, and the "
        "reason in the Why line. Do not name any other option. Add no other reason."
    )


def test_unrecorded_action_is_not_described():
    facts = dataclasses.replace(_facts(ROW_A, ACTIONS_A), actions=())
    instruction = _instruction(facts, "live")
    assert "that they" not in instruction
    assert instruction == (
        "In one or two short sentences, tell the player the verdict and the reason in the Why line. "
        "Do not name any other option."
    )


def test_system_prompt_asks_for_each_thing_once():
    assert "Say each thing once" in SYSTEM_PROMPT


def _why_line(facts):
    return next(line for line in build_messages(facts, "review")[1]["content"].splitlines()
                if line.startswith("Why:"))


# --------------------------------------------------------------------------
# #83: prompt v4, a cost always names both options, no loss inside the
# margin of error as a reason, no "mistake" in a correct Why line
# --------------------------------------------------------------------------

_NEGATIVE_WORDS = re.compile(r"\b(?:mistakes?|blunders?|inaccura\w*|misplay\w*|wrong|errors?)\b", re.I)


def _named_facts():
    for name in ALL_FIXTURES:
        yield name, _facts(*ALL_FIXTURES[name])


@pytest.mark.parametrize("mode", ["live", "review"])
def test_every_cost_in_a_best_action_why_line_names_both_options(mode):
    """S1: "costing 0.82bb" attached to the chosen action. v4 puts the number on the
    chosen action the right way round: "it saves 0.82bb compared with Fold"."""
    for name, facts in _named_facts():
        chosen = next((a for a in facts.actions if a.is_chosen), None)
        if chosen is None or not chosen.is_best:
            continue
        why = _why_line(facts)
        assert "would cost" not in why, (name, why)
        if "saves" in why:
            assert why.startswith(f"Why: {prompt_module._label(chosen)} is "), (name, why)
            assert re.search(r"; it saves .+ compared with [A-Z][^.]*\.$", why), (name, why)


def test_preflop_best_action_does_not_cite_a_loss_inside_the_margin_of_error():
    """N5: preflop, SE 0.39, Fold 0.05: the loss is noise, so it is not the reason."""
    row, actions = _preflop_btn("A5s", 0.0, 0.05, 0.39, "correct", chosen="r")
    why = _why_line(_facts(row, actions))
    assert why == (
        "Why: Raise to 2.5bb is the solver's best option here; Fold is close behind, inside the "
        "solver's margin of error (0.39bb)."
    )
    assert "0.05" not in why
    # The cost is still a fact in the Options list, and still in numbers().
    content = build_messages(_facts(row, actions), "review")[1]["content"]
    assert "- Fold: costs 0.05bb" in content


def test_preflop_best_action_over_the_margin_still_cites_the_cost():
    row, actions = _preflop_btn("A5s", 0.0, 0.4, 0.39, "correct", chosen="r")
    assert _why_line(_facts(row, actions)) == (
        "Why: Raise to 2.5bb is the solver's best option here; it saves 0.4bb compared with Fold."
    )


def test_preflop_loss_exactly_at_the_margin_counts_as_inside():
    row, actions = _preflop_btn("A5s", 0.0, 0.39, 0.39, "correct", chosen="r")
    assert "close behind, inside the solver's margin of error (0.39bb)" in _why_line(_facts(row, actions))


def test_preflop_loss_that_rounds_to_zero_is_inside_the_margin():
    row, actions = _preflop_btn("72o", 0.0, 0.004, 0.285, "correct", chosen="r")
    assert _why_line(_facts(row, actions)) == (
        "Why: Raise to 2.5bb is the solver's best option here; Fold is close behind, inside the "
        "solver's margin of error (0.28bb)."  # SE 0.285 -> toFixed(2) "0.28"
    )


def test_no_why_line_for_a_correct_or_acceptable_play_uses_a_negative_word():
    """Grounding rejects "mistake" on a correct play, so the Why line must not offer it."""
    for name, facts in _named_facts():
        if facts.verdict not in ("correct", "acceptable"):
            continue
        why = _why_line(facts)
        cleaned = why.replace("margin of error", "")
        assert not _NEGATIVE_WORDS.search(cleaned), (name, why)


def test_correct_over_margin_why_line_grounds_with_its_own_wording():
    from api.coach.grounding import check

    facts = _facts(*ALL_FIXTURES["33"])
    why = _why_line(facts).removeprefix("Why: ")
    assert check("You folded, which was correct. " + why, facts).ok


def test_system_prompt_forbids_comparing_equity_between_options():
    """N1: "the equity of calling is lower than the equity of folding" was invented."""
    assert "never compare equity between options" in SYSTEM_PROMPT
