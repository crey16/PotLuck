"""Facts for an eval case, built in-process from the pack (no DB).

``grade_decision`` returns the same fields ``play_decisions`` stores, so
``facts_from_rows`` over it gives the facts the API would build from the
seeded rows. The case id stands in for the decision id (it is never sent
anywhere and is not a database id).
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from api import play_solver as ps  # noqa: E402
from api.coach.facts import DecisionFacts, facts_from_rows  # noqa: E402
from api.coach.prompt import build_messages  # noqa: E402


def facts_for(case: dict) -> DecisionFacts:
    flop, index = ps.parse_source_hand_id(case["source_hand_id"])
    grade = ps.grade_decision(flop, index, case["node_path"], case["chosen_action_code"])
    row = dict(grade, id=case["case_id"], position=case["position"])
    return facts_from_rows(row)


def facts_text(case: dict) -> str:
    """The prompt's facts block: the user message up to the instruction."""
    user = build_messages(facts_for(case), "review")[1]["content"]
    return user.rsplit("\n\n", 1)[0]
