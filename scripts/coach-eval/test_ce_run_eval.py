import json
from pathlib import Path

import pytest

import run_eval
from client import CallResult

HERE = Path(__file__).resolve().parent
# The #61 cases: the counts below were written for 30.
ALL_CASES = json.loads((HERE / "eval-set.json").read_text())["cases"]
CASES = ALL_CASES[:30]
DECISIONS = {c["case_id"]: f"dec-{i:02d}" for i, c in enumerate(CASES)}
WARMUP = "dec-warm"


class FakeClient:
    def __init__(self, cached_on=None):
        self.calls = []
        self.cached_on = cached_on or set()
        self.stored = set()

    def explain(self, decision_id, mode, request_id):
        self.calls.append((decision_id, mode, request_id))
        cached = (decision_id, mode) in self.stored or (decision_id, mode) in self.cached_on
        self.stored.add((decision_id, mode))
        source = "template" if decision_id.endswith("03") else "llm"
        return CallResult(200, {"text": f"Coach says {mode}.", "source": source,
                                "ai": source != "template", "cached": cached}, 0.5)


def events_for(client):
    def read():
        out = []
        for decision_id, mode, rid in client.calls:
            out.append({"msg": "coach explanation", "rid": rid, "decision_id": decision_id,
                        "mode": mode, "source": "llm", "cached": False, "attempts": 1,
                        "elapsed_s": 0.4, "prompt_tokens": 300, "cached_tokens": 180,
                        "generated_tokens": 20, "finish_reason": "end_of_text"})
        return out
    return read


def make(tmp_path, client=None, reps=2):
    client = client or FakeClient()
    cleared = []

    def clear(ids):
        for key in list(client.stored):
            if key[0] in ids:
                client.stored.discard(key)
        cleared.append(list(ids))
        return 5

    meta = {"git_sha": "abc1234", "prompt_version": "coach-prompt:v1", "model": "smollm2-1.7b-instruct-q8",
            "engine_threads": 8, "engine_max_batch": 8, "hardware": "Apple M4 Pro, CPU only",
            "quiet_window": False}
    kwargs = dict(cases=CASES, decisions=DECISIONS, warmup_decision_id=WARMUP, client=client,
                  read_events=events_for(client), clear_cache=clear, reps=reps, label="t1",
                  date="2026-12-26", run_id="abcd1234", metadata=meta, results=tmp_path,
                  loadavg=lambda: 1.25, echo=False)
    return client, cleared, kwargs


def test_full_run_writes_json_and_md_with_metadata(tmp_path):
    client, cleared, kwargs = make(tmp_path)
    run = run_eval.run(**kwargs)
    assert (tmp_path / "2026-12-26-t1.json").exists()
    assert (tmp_path / "2026-12-26-t1.md").exists()
    meta = run["metadata"]
    for key in ("git_sha", "prompt_version", "model", "engine_threads", "engine_max_batch",
                "hardware", "load_before", "load_after", "quiet_window", "reps", "eval_set_sha256",
                "run_id"):
        assert key in meta, key
    assert meta["load_before"] == 1.25 and meta["reps"] == 2
    assert len(cleared) == 2
    assert set(cleared[0]) == set(DECISIONS.values()) | {WARMUP}
    assert run["cache_reset_rows"] == [5, 5]
    # 30 cases x 2 modes x 2 reps measured, plus the cache-hit pass.
    assert run["summary"]["all"]["calls"] == 120
    assert run["cache_hit"]["calls"] == 60 and run["cache_hit"]["cached"] == 60
    assert len(run["cases"]) == 30
    assert run["cases"][0]["live"]["text"]
    blob = json.dumps(run)
    assert "dec-" not in blob  # no decision ids in results


def test_warmup_is_called_first_and_excluded(tmp_path):
    client, _, kwargs = make(tmp_path, reps=1)
    run = run_eval.run(**kwargs)
    assert client.calls[0][0] == WARMUP and client.calls[0][1] == "live"
    assert all(s["case_id"] != "warmup" for s in run["samples"])
    assert run["summary"]["all"]["calls"] == 60


def test_live_order_differs_from_review_order(tmp_path):
    client, _, kwargs = make(tmp_path, reps=1)
    run_eval.run(**kwargs)
    measured = client.calls[1:61]
    live = [d for d, m, _ in measured if m == "live"]
    review = [d for d, m, _ in measured if m == "review"]
    assert [m for _, m, _ in measured] == ["live"] * 30 + ["review"] * 30
    assert sorted(live) == sorted(review) and live != review


def test_request_ids_are_valid_and_unique(tmp_path):
    import re

    client, _, kwargs = make(tmp_path, reps=2)
    run_eval.run(**kwargs)
    rids = [rid for _, _, rid in client.calls]
    assert len(set(rids)) == len(rids)
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{8,64}", rid) for rid in rids)
    assert rids[1].startswith("ce-abcd1234-")


def test_aborts_when_a_first_pass_reply_is_cached(tmp_path):
    client = FakeClient(cached_on={(DECISIONS[CASES[4]["case_id"]], "live")})
    _, _, kwargs = make(tmp_path, client=client)
    with pytest.raises(run_eval.CacheNotCleared):
        run_eval.run(**kwargs)
    assert list(tmp_path.iterdir()) == []


def test_server_fields_come_from_the_log(tmp_path):
    client, _, kwargs = make(tmp_path, reps=1)
    run = run_eval.run(**kwargs)
    sample = run["samples"][0]
    assert sample["elapsed_s"] == 0.4 and sample["attempts"] == 1
    assert sample["prompt_tokens"] == 300
    assert run["summary"]["by_mode"]["live"]["server_p95"] == 0.4


def test_503_is_recorded_not_raised(tmp_path):
    class Flaky(FakeClient):
        def explain(self, decision_id, mode, request_id):
            if decision_id == DECISIONS[CASES[0]["case_id"]] and mode == "review":
                self.calls.append((decision_id, mode, request_id))
                return CallResult(503, {"reason": "coach_unavailable"}, 3.0)
            return super().explain(decision_id, mode, request_id)

    _, _, kwargs = make(tmp_path, client=Flaky(), reps=1)
    kwargs["read_events"] = lambda: []
    run = run_eval.run(**kwargs)
    assert run["summary"]["all"]["unavailable_503"] == 1
    assert run["cache_hit"]["cached"] == 59


def test_a_404_aborts_because_the_seed_is_gone(tmp_path):
    class Wiped(FakeClient):
        def explain(self, decision_id, mode, request_id):
            if len(self.calls) > 5:
                self.calls.append((decision_id, mode, request_id))
                return CallResult(404, {"detail": "play decision not found"}, 0.01)
            return super().explain(decision_id, mode, request_id)

    _, _, kwargs = make(tmp_path, client=Wiped())
    with pytest.raises(run_eval.SeedMissing, match="seed_db.py"):
        run_eval.run(**kwargs)
    assert list(tmp_path.iterdir()) == []


def test_restart_mode_gives_every_pass_a_cold_engine(tmp_path):
    client, cleared, kwargs = make(tmp_path, reps=2)
    events = []
    kwargs["restart_engine"] = lambda: events.append("restart") or client.calls.append(("RESTART", "", ""))
    run = run_eval.run(**kwargs)
    restarts = [i for i, c in enumerate(client.calls) if c[0] == "RESTART"]
    assert len(restarts) == 4  # live + review pass, per rep
    for i in restarts:
        warm = client.calls[i + 1]
        assert warm[0] == WARMUP
    # Each pass's warm-up is in the pass's own mode and hits the engine (not the cache).
    modes = [client.calls[i + 1][1] for i in restarts]
    assert modes == ["live", "review", "live", "review"]
    assert [ids for ids in cleared if ids == [WARMUP]] == [[WARMUP]] * 4
    assert run["metadata"]["engine_restart_per_pass"] is True
    assert run["summary"]["all"]["calls"] == 120
    assert run["cache_hit"]["cached"] == 60


def test_select_split_keeps_only_that_split_and_all_keeps_everything():
    fresh = run_eval.select_split(ALL_CASES, "fresh")
    assert len(fresh) == 30 and {c["split"] for c in fresh} == {"fresh"}
    assert run_eval.select_split(ALL_CASES, "all") == ALL_CASES
    assert run_eval.select_split(ALL_CASES, "61") == CASES
    fresh81 = run_eval.select_split(ALL_CASES, "fresh81")
    assert len(fresh81) == 30 and {c["split"] for c in fresh81} == {"fresh81"}


def test_split_flag_accepts_fresh81():
    assert "fresh81" in run_eval.SPLITS


def test_split_flag_accepts_fresh83():
    assert "fresh83" in run_eval.SPLITS
    fresh83 = run_eval.select_split(ALL_CASES, "fresh83")
    assert len(fresh83) == 30 and {c["split"] for c in fresh83} == {"fresh83"}
