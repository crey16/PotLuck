import json
from pathlib import Path

import casefacts
from api.coach.prompt import build_messages

CASES = json.loads((Path(__file__).resolve().parent / "eval-set.json").read_text())["cases"]


def test_facts_match_the_case():
    for case in CASES:
        facts = casefacts.facts_for(case)
        assert facts.verdict == case["verdict"]
        assert facts.street == case["street"]
        assert facts.position == case["position"]
        assert list(facts.board) == case["board"]
        chosen = [a for a in facts.actions if a.is_chosen]
        assert len(chosen) == 1 and chosen[0].is_best == case["chosen_is_best"]
        assert facts.decision_id == case["case_id"]


def test_facts_text_is_the_prompt_user_message_without_the_instruction():
    case = CASES[10]
    text = casefacts.facts_text(case)
    user = build_messages(casefacts.facts_for(case), "review")[1]["content"]
    assert user.startswith(text)
    assert "Explain this decision" not in text
    assert text.startswith("Decision facts")
