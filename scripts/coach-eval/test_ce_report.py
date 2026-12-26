import json

import pytest

import metrics
import report


def _case(case_id, street="flop", verdict="correct", split="tune"):
    return {
        "case_id": case_id, "split": split, "street": street, "board": ["6s", "5d", "4h"],
        "position": "BB", "hand_class": "high_card", "chosen_label": "Check",
        "verdict": verdict, "chosen_is_best": True, "facing_bet": False,
        "live": {"text": f"Live text for {case_id}.", "source": "llm", "texts_differ": False},
        "review": {"text": f"Review text for {case_id}.", "source": "llm_retry", "texts_differ": False},
    }


def _sample(case_id, mode, source="llm", wall=1.0):
    return {"case_id": case_id, "mode": mode, "rep": 1, "status": 200, "source": source,
            "attempts": 1, "text": "x.", "wall_s": wall, "elapsed_s": wall - 0.1,
            "street": "flop", "verdict": "correct", "split": "tune",
            "finish_reason": "end_of_text", "prompt_tokens": 300, "cached_tokens": 100,
            "generated_tokens": 20, "cached": False, "grounding_failures": []}


def make_run(label="v1", wall=1.0, source="llm"):
    cases = [_case("flop-01"), _case("river-02", street="river", verdict="blunder", split="holdout")]
    samples = [_sample(c["case_id"], m, source, wall) for c in cases for m in ("live", "review")]
    return {
        "label": label,
        "date": "2026-12-26",
        "metadata": {
            "git_sha": "abc1234", "prompt_version": "coach-prompt:v1",
            "model": "smollm2-1.7b-instruct-q8", "engine_threads": 8, "engine_max_batch": 8,
            "hardware": "Apple M4 Pro, CPU only", "load_before": 1.2, "load_after": 1.5,
            "quiet_window": True, "reps": 1,
        },
        "summary": metrics.summarize(samples),
        "cache_hit": {"calls": 4, "cached": 4, "wall_p50": 0.05},
        "flags": {"texts": 4, "flagged_texts": 0, "flags": {}},
        "cases": cases,
        "samples": samples,
    }


def test_write_and_load_round_trip(tmp_path):
    run = make_run()
    json_path, md_path = report.write_run(run, tmp_path)
    assert json_path.name == "2026-12-26-v1.json"
    assert md_path.name == "2026-12-26-v1.md"
    assert report.load_run(json_path) == run
    md = md_path.read_text()
    assert "coach-prompt:v1" in md and "Apple M4 Pro, CPU only" in md


def test_every_sample_text_appears_in_markdown():
    run = make_run()
    md = report.render_run(run)
    for case in run["cases"]:
        assert case["live"]["text"] in md
        assert case["review"]["text"] in md
        assert case["case_id"] in md
        assert "6s 5d 4h" in md


@pytest.mark.parametrize("bad", [
    "contact me at someone@example.com",
    "decision 3f2a1c4e-9b7d-4e2f-8a1b-0c9d8e7f6a5b",
    "path /Users/someone/code",
    "path /home/someone/code",
    "seeded as player2",
    "Player1 owns it",
    "token eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk",
])
def test_sanitizer_fails_on_private_strings(bad):
    with pytest.raises(report.SanitizerError):
        report.sanitize(bad)


def test_sanitizer_fails_on_extra_private_words():
    with pytest.raises(report.SanitizerError):
        report.sanitize("built on mybox.local", extra=["mybox"])


def test_sanitizer_passes_clean_text():
    report.sanitize(report.render_run(make_run()))
    report.sanitize(json.dumps(make_run()))


def test_write_refuses_a_run_that_leaks(tmp_path):
    run = make_run()
    run["cases"][0]["live"]["text"] = "see /Users/someone/x"
    with pytest.raises(report.SanitizerError):
        report.write_run(run, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_before_after_table():
    before = make_run("v1", wall=2.0, source="llm_retry")
    after = make_run("v2", wall=1.0, source="llm")
    md = report.render_comparison(before, after)
    assert "| metric | v1 | v2 |" in md
    assert "grounded on first try" in md
    lines = [line for line in md.splitlines() if line.startswith("| grounded on first try")]
    assert "0.0%" in lines[0] and "100.0%" in lines[0]
    assert "live server p95" in md


def test_final_report_includes_both_runs_and_rubric(tmp_path):
    before, after = make_run("v1"), make_run("v2")
    rubric = {"v1": {"F": 50.0, "N": 75.0, "C": 100.0, "n": 4}, "v2": {"F": 100.0, "N": 100.0, "C": 100.0, "n": 4}}
    md = report.render_final(before, after, rubric=rubric, decision="v2 shipped")
    assert "v2 shipped" in md
    assert "rubric F" in md
    assert "Known limits" in md
    for case in after["cases"]:
        assert case["live"]["text"] in md
    report.sanitize(md)


def test_find_run_picks_latest(tmp_path):
    for date in ("2026-12-25", "2026-12-26"):
        run = make_run()
        run["date"] = date
        report.write_run(run, tmp_path)
    assert report.find_run(tmp_path, "v1").name == "2026-12-26-v1.json"


def test_final_report_carries_extra_sections():
    md = report.render_final(make_run("v1"), make_run("v2"), notes="## Tuning\n\nDraft table here.")
    assert "## Tuning\n\nDraft table here." in md
    assert md.index("## Tuning") < md.index("## Known limits")


def test_before_after_table_counts_action_swaps():
    before, after = make_run("v2"), make_run("v3")
    before["cases"][0]["live"]["text"] = "You bet to 3.6bb, which is correct."
    md = report.render_comparison(before, after)
    assert "| action swaps (auto) | 1/4 | 0/4 |" in md


def test_main_writes_to_the_named_file_and_never_over_the_dated_one(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "RESULTS", tmp_path)
    for label in ("v2", "v3"):
        report.write_run(make_run(label), tmp_path)
    (tmp_path / "2026-12-26.md").write_text("old report\n")
    assert report.main(["--before", "v2", "--after", "v3", "--date", "2026-12-26",
                        "--name", "2026-12-26-prompt-v3"]) == 0
    assert (tmp_path / "2026-12-26.md").read_text() == "old report\n"
    assert (tmp_path / "2026-12-26-prompt-v3.md").read_text().startswith("# Coach eval: v2 vs v3")


# --------------------------------------------------------------------------
# #83: cost misattributions in the before/after table
# --------------------------------------------------------------------------

from api.coach.facts import ActionFact, DecisionFacts  # noqa: E402

_PF = DecisionFacts(
    decision_id="x", street="preflop", board=(), hand_class="A5s", board_texture="preflop",
    position="BTN", pot_bb=None, to_call_bb=None, equity_pct=None, ev_tolerance_bb=0.39,
    verdict="correct", grading_source="solver", alternatives_complete=True,
    actions=(
        ActionFact("Fold", "fold", None, None, 0.82, False, False),
        ActionFact("Raise to 2.5bb", "raise", 2.5, None, 0.0, True, True),
    ),
)


def test_before_after_table_counts_cost_misattributions(monkeypatch):
    monkeypatch.setattr(report, "_facts_for", lambda case_id: _PF)
    before, after = make_run("v3"), make_run("v4")
    before["cases"][0]["live"]["text"] = "You raised to 2.5bb, the best option, costing 0.82bb."
    after["cases"][0]["live"]["text"] = "You raised to 2.5bb, the best option; Fold would cost 0.82bb more."
    md = report.render_comparison(before, after)
    assert "| cost misattributions shown (auto) | 1/4 | 0/4 |" in md


def test_before_after_table_counts_first_tries_rejected_for_misattribution(monkeypatch):
    monkeypatch.setattr(report, "_facts_for", lambda case_id: None)
    before, after = make_run("v3"), make_run("v4")
    before["samples"][0]["grounding_failures"] = [
        {"attempt": 0, "unmatched": [], "contradictions": [], "misattributed": ["0.82bb"]}]
    before["samples"][1]["grounding_failures"] = [
        {"attempt": 0, "unmatched": ["9bb"], "contradictions": []}]  # pre-#83 log line
    md = report.render_comparison(before, after)
    assert "| first tries rejected: wrong-option cost | 1/4 | 0/4 |" in md
    assert "| first tries rejected: number not a fact | 1/4 | 0/4 |" in md
    assert "| first tries rejected: verdict contradiction | 0/4 | 0/4 |" in md


def test_misattribution_count_skips_cases_without_facts(monkeypatch):
    monkeypatch.setattr(report, "_facts_for", lambda case_id: None)
    md = report.render_comparison(make_run("v3"), make_run("v4"))
    assert "| cost misattributions shown (auto) | 0/4 | 0/4 |" in md


def test_facts_for_reads_the_committed_eval_set():
    facts = report._facts_for("fresh83-preflop-01")
    assert facts is not None and facts.street == "preflop"
    assert report._facts_for("no-such-case") is None


def test_before_after_table_counts_texts_that_never_state_the_verdict(monkeypatch):
    monkeypatch.setattr(report, "_facts_for", lambda case_id: None)
    before, after = make_run("v3"), make_run("v4")
    after["cases"][1]["live"]["text"] = "You checked, a blunder."  # river-02 is a blunder
    md = report.render_comparison(before, after)
    # make_run's correct case texts never say "correct"; its blunder texts never say "blunder".
    assert "| verdict not stated (auto) | 4/4 | 3/4 |" in md


def test_misattributions_works_when_run_as_a_script():
    # report.py runs as `python report.py` with only this folder on sys.path;
    # the D11 check must still import (#83: it raised ModuleNotFoundError).
    import subprocess
    import sys
    from pathlib import Path

    here = Path(__file__).resolve().parent
    out = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, '.'); import report; "
         "print(report._misattributions({'cases': []}))"],
        cwd=here, capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr
