import pytest

import rubric


def entries():
    out = []
    n = 0
    for label in ("v1", "v2"):
        for case_id, split in (("flop-01", "tune"), ("river-02", "holdout")):
            for mode in ("live", "review"):
                n += 1
                out.append({"label": label, "case_id": case_id, "split": split, "mode": mode,
                            "text": f"Coach text number {n}.",
                            "facts_text": "Decision facts\nStreet: flop\nVerdict: Correct"})
    return out


def test_export_is_seeded():
    md, key = rubric.export(entries(), seed=7)
    assert rubric.export(entries(), seed=7) == (md, key)
    assert rubric.export(entries(), seed=8)[0] != md


def test_export_hides_labels_and_shuffles():
    md, key = rubric.export(entries(), seed=7)
    assert len(key) == 8
    for item_id, where in key.items():
        assert item_id in md
        assert set(where) == {"label", "case_id", "split", "mode"}
    blind = md.split("## Items", 1)[1]
    for word in ("v1", "v2", "flop-01", "river-02", "live", "review", "tune", "holdout"):
        assert word not in blind, word
    for n in range(1, 9):
        assert f"Coach text number {n}." in blind
    order = [key[i]["label"] for i in sorted(key)]
    assert order != sorted(order)  # shuffled, not grouped by version
    assert "one or two short sentences" in blind and "no more than four sentences" in blind


def _scores(key, value=1):
    return {i: {"F": value, "N": value, "C": value} for i in key}


def test_import_maps_scores_back_by_key():
    _, key = rubric.export(entries(), seed=3)
    scores = _scores(key)
    for item_id, where in key.items():
        if where["label"] == "v1" and where["mode"] == "live":
            scores[item_id]["F"] = 0
    summary = rubric.import_scores(scores, key)
    assert summary["v1"]["F"] == 50.0
    assert summary["v1"]["N"] == 100.0
    assert summary["v2"]["F"] == 100.0
    assert summary["v1"]["n"] == 4
    assert summary["v1"]["by_split"]["tune"]["F"] == 50.0
    assert summary["v1"]["by_split"]["holdout"]["n"] == 2


def test_import_refuses_a_partial_file():
    _, key = rubric.export(entries(), seed=3)
    scores = _scores(key)
    scores.pop(sorted(scores)[0])
    with pytest.raises(rubric.RubricError, match="missing"):
        rubric.import_scores(scores, key)


def test_import_refuses_unknown_ids_and_bad_values():
    _, key = rubric.export(entries(), seed=3)
    scores = _scores(key)
    scores["R999"] = {"F": 1, "N": 1, "C": 1}
    with pytest.raises(rubric.RubricError, match="unknown"):
        rubric.import_scores(scores, key)
    scores = _scores(key)
    scores[sorted(scores)[0]]["F"] = 2
    with pytest.raises(rubric.RubricError):
        rubric.import_scores(scores, key)
    scores = _scores(key)
    del scores[sorted(scores)[0]]["C"]
    with pytest.raises(rubric.RubricError):
        rubric.import_scores(scores, key)


def test_entries_from_run_skips_missing_texts():
    run = {"label": "v1", "cases": [
        {"case_id": "flop-01", "split": "tune", "live": {"text": "A."}, "review": {"text": None}},
    ]}
    out = rubric.entries_from_run(run, facts=lambda case_id: f"facts {case_id}")
    assert out == [{"label": "v1", "case_id": "flop-01", "split": "tune", "mode": "live",
                    "text": "A.", "facts_text": "facts flop-01"}]


def test_entries_prefer_facts_stored_with_the_case():
    run = {"label": "draft1", "cases": [
        {"case_id": "wide-001", "split": "wide", "facts_text": "stored facts",
         "live": {"text": "A."}, "review": {"text": "B."}},
    ]}
    out = rubric.entries_from_run(run, facts=lambda case_id: 1 / 0)
    assert [e["facts_text"] for e in out] == ["stored facts", "stored facts"]


def test_export_split_choices_include_fresh83(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as err:
        rubric.main(["export", "--split", "nosuch"])
    assert err.value.code == 2
    assert "fresh83" in rubric.SPLITS
