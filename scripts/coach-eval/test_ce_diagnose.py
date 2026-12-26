import json
from pathlib import Path

import pytest

import diagnose
from api.coach.engine import EngineClient
from api.coach.testing import FakeEngine, FakeResponse

CASES = json.loads((Path(__file__).resolve().parent / "eval-set.json").read_text())["cases"]
CASE = next(c for c in CASES if c["street"] == "flop" and c["verdict"] == "correct")


@pytest.fixture
def engine():
    with FakeEngine("k-test") as fake:
        yield fake, EngineClient(fake.url, "k-test")


def test_reports_the_rejected_text_and_reasons_then_retry_success(engine, capsys):
    fake, client = engine
    fake.queue(
        FakeResponse.ok(" You lost 7.77bb here, a big mistake."),
        FakeResponse.ok(" You made this decision on the flop."),
    )
    result = diagnose.diagnose_case(CASE, "live", client)
    assert result["source"] == "llm_retry"
    assert result["text"] == "You made this decision on the flop."
    first, second = result["attempts"]
    assert first["ok"] is False
    assert "7.77bb" in first["unmatched"]
    assert first["contradictions"]
    assert first["text"] == "You lost 7.77bb here, a big mistake."
    assert second["ok"] is True
    assert [r.json["seed"] for r in fake.requests if r.path == "/generate"] == [0, 1]
    diagnose.print_case(CASE, "live", result)
    out = capsys.readouterr().out
    assert "REJECTED" in out and "7.77bb" in out


def test_two_failures_fall_back_to_the_template(engine):
    fake, client = engine
    fake.queue(FakeResponse.ok(" It costs 9.99bb."), FakeResponse.ok(" It costs 8.88bb."))
    result = diagnose.diagnose_case(CASE, "review", client)
    assert result["source"] == "template"
    assert len(result["attempts"]) == 2
    assert result["text"]


def test_run_writes_a_rubric_compatible_file(engine, tmp_path):
    fake, client = engine
    cases = [c for c in CASES if c["split"] == "tune"][:2]
    fake.queue(*[FakeResponse.ok(" You made this decision.") for _ in range(4)])
    out = tmp_path / "diagnose-draft1.json"
    data = diagnose.run(cases, client, label="draft1", out=out, modes=("live", "review"), echo=False)
    saved = json.loads(out.read_text())
    assert saved == data
    assert saved["label"] == "draft1"
    assert [c["case_id"] for c in saved["cases"]] == [c["case_id"] for c in cases]
    assert saved["cases"][0]["live"]["source"] == "llm"
    assert saved["summary"]["engine_called"] == 4
    assert saved["summary"]["grounded_first_pct"] == 100.0


def test_select_cases_keeps_holdout_out_by_default():
    tune = diagnose.select_cases(CASES, "tune")
    assert tune and all(c["split"] == "tune" for c in tune)
    assert len(diagnose.select_cases(CASES, "all")) == 120


def test_select_cases_fresh_is_the_78_holdout():
    fresh = diagnose.select_cases(CASES, "fresh")
    assert len(fresh) == 30 and all(c["case_id"].startswith("fresh-") for c in fresh)


def test_unseen_wide_sample_avoids_every_eval_hand_and_the_61_wide_sample():
    import build_eval_set as bes

    old = {c["source_hand_id"] for c in CASES[:30]}
    seen_wide = {c["source_hand_id"] for c in bes.wide_cases(200, seed=200, exclude=old)}
    sample = diagnose.unseen_wide_cases(200, seed=78, cases=CASES)
    hands = {c["source_hand_id"] for c in sample}
    assert len(sample) == 200 and len(hands) == 200
    assert not hands & {c["source_hand_id"] for c in CASES}
    assert not hands & seen_wide


def test_select_cases_fresh81_is_the_81_split():
    fresh81 = diagnose.select_cases(CASES, "fresh81")
    assert len(fresh81) == 30 and all(c["case_id"].startswith("fresh81-") for c in fresh81)


def test_wide_seed_78_reproduces_the_78_sample_exactly():
    import build_eval_set as bes

    assert diagnose.unseen_wide_cases(200, seed=78, cases=CASES) == bes.seen_wide_samples(CASES)[78]


def test_wide_seed_81_reproduces_the_81_sample_exactly():
    import build_eval_set as bes

    sample = diagnose.unseen_wide_cases(200, seed=81, cases=CASES)
    assert sample == bes.seen_wide_samples(CASES)[81]
    assert not {c["source_hand_id"] for c in sample} & {c["source_hand_id"] for c in CASES}


def test_select_cases_fresh83_is_the_83_split():
    fresh83 = diagnose.select_cases(CASES, "fresh83")
    assert len(fresh83) == 30 and all(c["case_id"].startswith("fresh83-") for c in fresh83)


def test_default_wide_seed_is_83():
    import build_eval_set as bes

    assert bes.FRESH83_SEED == 83
    assert diagnose.DEFAULT_WIDE_SEED == 83


def test_new_wide_seed_avoids_every_case_and_every_earlier_wide_sample():
    import build_eval_set as bes

    sample = diagnose.unseen_wide_cases(200, seed=83, cases=CASES)
    hands = {c["source_hand_id"] for c in sample}
    assert len(hands) == 200
    assert not hands & {c["source_hand_id"] for c in CASES}
    for earlier in bes.seen_wide_samples(CASES).values():
        assert not hands & {c["source_hand_id"] for c in earlier}


def test_wide_sample_is_seeded_and_avoids_eval_hands():
    a = diagnose.wide_cases(40, seed=5, exclude={c["source_hand_id"] for c in CASES})
    b = diagnose.wide_cases(40, seed=5, exclude={c["source_hand_id"] for c in CASES})
    assert a == b and len(a) == 40
    assert not {c["source_hand_id"] for c in a} & {c["source_hand_id"] for c in CASES}
    assert len({c["source_hand_id"].split("/")[1].split("#")[0] for c in a}) > 6
    for c in a:
        assert c["split"] == "wide"
        assert c["verdict"] != "ungraded"


def test_run_stores_the_facts_text_for_the_rubric(engine, tmp_path):
    fake, client = engine
    fake.queue(FakeResponse.ok(" You made this decision."))
    case = diagnose.wide_cases(1, seed=9)[0]
    data = diagnose.run([case], client, label="d", out=tmp_path / "d.json", modes=("live",), echo=False)
    assert data["cases"][0]["facts_text"].startswith("Decision facts")


def test_a_misattributed_cost_is_rejected_shown_and_counted(engine, tmp_path, capsys):
    fake, client = engine
    case = next(c for c in CASES if c["case_id"] == "fresh83-preflop-01")
    fake.queue(
        FakeResponse.ok(" You raised to 2.5bb, the solver's best option, costing 0.14bb."),
        FakeResponse.ok(" You raised to 2.5bb, the solver's best option."),
    )
    data = diagnose.run([case], client, label="d", out=tmp_path / "d.json", modes=("live",), echo=True)
    first = data["cases"][0]["live"]["attempts"][0]
    assert first["ok"] is False and first["misattributed"] == ["0.14bb"]
    assert data["first_try_rejections"] == {"unmatched": 0, "contradictions": 0, "misattributed": 1,
                                             "empty": 0, "calls": 1}
    assert "misattributed=['0.14bb']" in capsys.readouterr().out
