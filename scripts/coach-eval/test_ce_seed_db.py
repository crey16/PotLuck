import json
import os
import stat
import uuid
from pathlib import Path

import pytest

import seed_db
from api import play_solver as ps

HERE = Path(__file__).resolve().parent
EVAL_SET = json.loads((HERE / "eval-set.json").read_text("utf8"))
CASES = EVAL_SET["cases"]
PRE = next(c for c in CASES if c["street"] == "preflop")
POST = next(c for c in CASES if c["street"] != "preflop")


# --- the request plan (pure) ---------------------------------------------


def test_ids_are_deterministic_uuid5():
    a = seed_db.plan_case(POST)
    b = seed_db.plan_case(POST)
    assert a == b
    assert uuid.UUID(a.client_hand_id).version == 5
    for d in a.decisions:
        assert uuid.UUID(d.client_decision_id).version == 5
    other = seed_db.plan_case(next(c for c in CASES if c is not POST and c["street"] != "preflop"))
    assert other.client_hand_id != a.client_hand_id


def test_preflop_case_goes_to_the_preflop_session():
    plan = seed_db.plan_case(PRE)
    assert plan.session == "preflop"
    assert [(d.node_path, d.action) for d in plan.decisions] == [("preflop", PRE["chosen_action_code"])]
    assert plan.decisions[0].is_target
    assert seed_db.plan_case(POST).session == "postflop"


def test_sessions_have_the_right_stopping_points():
    sessions = seed_db.plan_sessions()
    assert sessions["preflop"].config == {"stopping_point": "preflop"}
    assert sessions["postflop"].config == {"stopping_point": "river"}
    assert uuid.UUID(sessions["preflop"].client_session_id).version == 5
    assert sessions["preflop"].client_session_id != sessions["postflop"].client_session_id


def test_postflop_plan_replays_every_step_and_ends_at_a_terminal():
    plan = seed_db.plan_case(POST)
    assert [(d.node_path, d.action) for d in plan.decisions] == [
        (s["node_path"], s["action"]) for s in POST["steps"]
    ]
    targets = [d for d in plan.decisions if d.is_target]
    assert len(targets) == 1 and targets[0].node_path == POST["node_path"]
    flop, index = ps.parse_source_hand_id(POST["source_hand_id"])
    saved = [(ps.stable_node_id(POST["source_hand_id"], d.node_path), d.action) for d in plan.decisions]
    _, terminal = ps.next_node_or_end(flop, index, saved)
    assert terminal is not None
    # After the target, every hero node takes its most frequent action.
    _, instance = ps.get_hand(flop, index)
    after = plan.decisions[plan.decisions.index(targets[0]) + 1:]
    for d in after:
        node = instance["nodes"]["" if d.node_path == "root" else d.node_path]
        assert node["f"][node["a"].index(d.action)] == max(node["f"])


def test_completion_comes_last():
    plan = seed_db.plan_case(POST)
    assert plan.complete is True
    assert seed_db.plan_case(PRE).complete is True


# --- running the plan against a stub API ---------------------------------


class StubApi:
    """Records calls and grades with the real pack, like the API does."""

    def __init__(self, override_verdict=None):
        self.calls = []
        self.override = override_verdict
        self.hands = {}

    def create_session(self, client_session_id, config):
        self.calls.append(("session", client_session_id))
        return {"id": f"s-{client_session_id[:8]}"}

    def create_hand(self, session_id, client_hand_id, source_hand_id):
        self.calls.append(("hand", client_hand_id))
        self.hands[f"h-{client_hand_id[:8]}"] = source_hand_id
        return {"id": f"h-{client_hand_id[:8]}"}

    def create_decision(self, hand_id, client_decision_id, node_path, action):
        self.calls.append(("decision", client_decision_id))
        flop, index = ps.parse_source_hand_id(self.hands[hand_id])
        verdict = ps.grade_decision(flop, index, node_path, action)["verdict"]
        if self.override:
            verdict = self.override
        return {"id": str(uuid.uuid5(uuid.NAMESPACE_OID, client_decision_id)), "verdict": verdict}

    def complete_hand(self, hand_id):
        self.calls.append(("complete", hand_id))
        return {"id": hand_id, "status": "completed"}


def test_run_seeds_everything_and_writes_a_private_file(tmp_path, capsys):
    out = tmp_path / ".local" / "decisions.json"
    api = StubApi()
    result = seed_db.run(CASES[:3], api, out)
    assert set(result["cases"]) == {c["case_id"] for c in CASES[:3]}
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    saved = json.loads(out.read_text())
    assert saved == result
    for c in CASES[:3]:
        uuid.UUID(saved["cases"][c["case_id"]]["decision_id"])
    assert sum(1 for kind, _ in api.calls if kind == "complete") == 3
    assert "decision_id" not in capsys.readouterr().out  # ids are not printed


def test_run_records_followup_decisions_for_the_warmup(tmp_path):
    out = tmp_path / "decisions.json"
    post = [c for c in CASES if c["street"] != "preflop"]
    result = seed_db.run(post, StubApi(), out)
    assert result["warmup_decision_id"]
    targets = {v["decision_id"] for v in result["cases"].values()}
    assert result["warmup_decision_id"] not in targets


def test_run_stops_on_a_verdict_mismatch(tmp_path):
    out = tmp_path / "decisions.json"
    api = StubApi(override_verdict="ungraded")
    with pytest.raises(seed_db.SeedMismatch, match=CASES[0]["case_id"]):
        seed_db.run(CASES, api, out)
    # Nothing after the mismatching target was sent.
    assert api.calls[-1][0] == "decision"
    assert not out.exists()


def test_rerun_is_idempotent(tmp_path):
    out = tmp_path / "decisions.json"
    first = seed_db.run(CASES[:4], StubApi(), out)
    second = seed_db.run(CASES[:4], StubApi(), out)
    assert first == second


def test_reset_deletes_only_the_two_eval_sessions_of_the_eval_user():
    from test_ce_cache import FakeConn

    log = []
    user = "11111111-2222-3333-4444-555555555555"
    count = seed_db.reset("postgresql://postgres:postgres@127.0.0.1:54322/postgres", user,
                          connect=lambda dsn, **k: FakeConn(log, rowcount=2))
    assert count == 2
    (sql, params), = log
    assert " ".join(sql.split()).lower() == (
        "delete from play_sessions where user_id = %s and client_session_id = any(%s::uuid[])")
    sessions = seed_db.plan_sessions()
    assert params == (user, sorted(s.client_session_id for s in sessions.values()))


def test_reset_refuses_a_remote_dsn():
    from localonly import LocalOnlyError

    with pytest.raises(LocalOnlyError):
        seed_db.reset("postgresql://u:p@db.example.com/x", "11111111-2222-3333-4444-555555555555",
                      connect=lambda *a, **k: 1 / 0)


def test_every_client_id_is_unique_across_the_61_fresh_and_fresh81_cases():
    plans = [seed_db.plan_case(c) for c in CASES]
    hands = [p.client_hand_id for p in plans]
    decisions = [d.client_decision_id for p in plans for d in p.decisions]
    assert len(plans) == 90
    assert len(set(hands)) == len(hands)
    assert len(set(decisions)) == len(decisions)
