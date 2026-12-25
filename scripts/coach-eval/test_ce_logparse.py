import json

import logparse

D1 = "aaaaaaaa-0000-0000-0000-000000000001"
D2 = "aaaaaaaa-0000-0000-0000-000000000002"


def line(**fields):
    return json.dumps({"ts": "2026-12-25T10:00:00.000Z", "level": "INFO",
                       "logger": "api.coach.service", **fields})


LOG = [
    "INFO:     Started server process [123]",
    "INFO:     127.0.0.1:5000 - \"POST /api/coach/explain HTTP/1.1\" 200 OK",
    line(msg="coach grounding failed", logger="api.coach.grounding", decision_id=D1, attempt=0,
         unmatched=["one"], contradictions=[]),
    line(msg="coach explanation", rid="ce-r1", decision_id=D1, mode="live", source="llm_retry",
         cached=False, attempts=2, elapsed_s=1.9, prompt_tokens=340, cached_tokens=180,
         generated_tokens=30, finish_reason="end_of_text"),
    "{not json",
    line(msg="coach grounding failed", logger="api.coach.grounding", decision_id=D1, attempt=0,
         unmatched=[], contradictions=["mistake"]),
    line(msg="coach grounding failed", logger="api.coach.grounding", decision_id=D1, attempt=1,
         unmatched=["4"], contradictions=[]),
    line(msg="coach explanation", rid="ce-r2", decision_id=D1, mode="review", source="template",
         cached=False, attempts=2, elapsed_s=3.1, prompt_tokens=350, cached_tokens=0,
         generated_tokens=90, finish_reason="length"),
    line(msg="coach unavailable", level="WARNING", rid="ce-r3", decision_id=D2, mode="live",
         attempts=1, error="EngineUnavailable"),
    '["a list"]',
]


def test_parse_skips_noise():
    events = logparse.parse_lines(LOG)
    assert [e["msg"] for e in events] == [
        "coach grounding failed", "coach explanation", "coach grounding failed",
        "coach grounding failed", "coach explanation", "coach unavailable",
    ]


def test_join_by_rid_and_attach_failures_in_order():
    calls = [
        {"rid": "ce-r1", "decision_id": D1, "mode": "live"},
        {"rid": "ce-r2", "decision_id": D1, "mode": "review"},
        {"rid": "ce-r3", "decision_id": D2, "mode": "live"},
        {"rid": "ce-r4", "decision_id": D2, "mode": "review"},
    ]
    joined = logparse.join(calls, logparse.parse_lines(LOG))
    r1, r2, r3, r4 = (joined[c["rid"]] for c in calls)
    assert r1["explanation"]["source"] == "llm_retry"
    assert [f["unmatched"] for f in r1["grounding_failures"]] == [["one"]]
    assert [f["attempt"] for f in r2["grounding_failures"]] == [0, 1]
    assert r2["grounding_failures"][0]["contradictions"] == ["mistake"]
    assert r2["explanation"]["finish_reason"] == "length"
    assert r3["explanation"] is None
    assert r3["unavailable"]["error"] == "EngineUnavailable"
    assert r4 == {"explanation": None, "unavailable": None, "grounding_failures": []}


def test_failures_for_another_decision_are_not_attached():
    log = [
        line(msg="coach grounding failed", decision_id=D2, attempt=0, unmatched=["9"], contradictions=[]),
        line(msg="coach explanation", rid="ce-x", decision_id=D1, mode="live", source="llm"),
    ]
    joined = logparse.join([{"rid": "ce-x", "decision_id": D1, "mode": "live"}],
                           logparse.parse_lines(log))
    assert joined["ce-x"]["grounding_failures"] == []


def test_read_file(tmp_path):
    path = tmp_path / "api.log"
    path.write_text("\n".join(LOG) + "\n")
    assert len(logparse.read_events(path)) == 6
    assert logparse.read_events(tmp_path / "missing.log") == []
