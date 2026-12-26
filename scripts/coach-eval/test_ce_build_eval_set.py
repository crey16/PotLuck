import dataclasses
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

import build_eval_set as bes
from api import play_solver as ps

HERE = Path(__file__).resolve().parent
COMMITTED = HERE / "eval-set.json"


#: sha256 of ``dumps({"cases": cases[:60]})`` for the eval set #78 committed.
EXPECTED_FIRST_60_SHA256 = "2e8e6c82a7bab8946eea4e817e26620752dc19bb437b9253188b4b5d7ebb4c1e"


@pytest.fixture(scope="module")
def fixture():
    return bes.load_fixture()


@pytest.fixture(scope="module")
def manifest(fixture):
    return bes.build(fixture, seed=bes.DEFAULT_SEED)


def _postflop(cases):
    return [c for c in cases if c["street"] != "preflop"]


def test_same_seed_is_byte_identical(fixture, manifest):
    again = bes.build(fixture, seed=bes.DEFAULT_SEED)
    assert bes.dumps(again) == bes.dumps(manifest)
    assert bes.dumps(manifest).endswith("\n")


def test_a_different_seed_picks_different_cases(fixture, manifest):
    other = bes.build(fixture, seed=bes.DEFAULT_SEED + 1)
    assert bes.dumps(other) != bes.dumps(manifest)


def test_thirty_cases_with_unique_ids_and_hands(manifest):
    cases = manifest["cases"]
    assert len(cases) == 30
    assert len({c["case_id"] for c in cases}) == 30
    assert len({c["source_hand_id"] for c in cases}) == 30


def test_preflop_quotas(manifest):
    pre = [c for c in manifest["cases"] if c["street"] == "preflop"]
    assert len(pre) == 6
    kinds = Counter(
        (c["position"], c["chosen_action_code"], c["verdict"], c["chosen_is_best"]) for c in pre
    )
    assert kinds[("BTN", "r", "correct", True)] == 1
    assert kinds[("BB", "c", "correct", True)] == 1
    folds = [c for c in pre if c["chosen_action_code"] == "f"]
    assert len(folds) == 4
    assert sum(1 for c in folds if c["verdict"] == "correct" and not c["chosen_is_best"]) == 1
    assert sum(1 for c in folds if c["verdict"] == "inaccuracy") == 1
    blunders = [c for c in folds if c["verdict"] == "blunder"]
    assert sorted(c["position"] for c in blunders) == ["BB", "BTN"]
    for c in pre:
        assert [s["node_path"] for s in c["steps"]] == ["preflop"]


def test_postflop_quotas(manifest):
    post = _postflop(manifest["cases"])
    assert len(post) == 24
    assert Counter(c["street"] for c in post) == {"flop": 8, "turn": 8, "river": 8}
    verdicts = Counter(c["verdict"] for c in post)
    assert verdicts == {"correct": 9, "acceptable": 3, "inaccuracy": 6, "blunder": 6}
    correct = [c for c in post if c["verdict"] == "correct"]
    assert sum(c["chosen_is_best"] for c in correct) >= 3
    assert sum(not c["chosen_is_best"] for c in correct) >= 2
    assert sum(c["facing_bet"] for c in post) >= 8
    assert sum(not c["facing_bet"] for c in post) >= 8
    assert sum(c["position"] == "BTN" for c in post) >= 8
    assert sum(c["position"] == "BB" for c in post) >= 8
    assert len({c["source_hand_id"].split("/")[1].split("#")[0] for c in post}) >= 4
    assert len({c["hand_class"] for c in post}) >= 5


def test_no_ungraded_or_reference(manifest):
    for c in manifest["cases"]:
        assert c["verdict"] != "ungraded"


def test_split_counts(manifest):
    cases = manifest["cases"]
    hold = [c for c in cases if c["split"] == "holdout"]
    assert len(hold) == 12
    assert sum(c["split"] == "tune" for c in cases) == 18
    # 2 preflop + 3 per street, plus 1 acceptable on top (Plan D3).
    plain = [c for c in hold if c["verdict"] != "acceptable"]
    assert Counter(c["street"] for c in plain) == {"preflop": 2, "flop": 3, "turn": 3, "river": 3}
    assert sum(c["verdict"] == "acceptable" for c in hold) == 1


def _check_case_against_pack(case):
    flop, index = ps.parse_source_hand_id(case["source_hand_id"])
    stable = case["source_hand_id"]
    saved = []
    target_seen = False
    for step in case["steps"]:
        expected, terminal = ps.next_node_or_end(flop, index, saved)
        assert terminal is None, f"{case['case_id']}: step after the hand ended"
        assert expected == ps.stable_node_id(stable, step["node_path"])
        saved.append((expected, step["action"]))
        if step["node_path"] == case["node_path"]:
            assert step["action"] == case["chosen_action_code"]
            target_seen = True
    assert target_seen
    grade = ps.grade_decision(flop, index, case["node_path"], case["chosen_action_code"])
    assert grade["verdict"] == case["verdict"]
    assert grade["street"] == case["street"]
    assert grade["hand_class"] == case["hand_class"]
    assert grade["board_cards"] == case["board"]
    return flop, index, saved


def test_every_case_regrades_and_follows_the_branch(manifest):
    for case in manifest["cases"]:
        flop, index, saved = _check_case_against_pack(case)
        if case["street"] == "preflop":
            continue
        # A postflop case is played through to a terminal.
        _, terminal = ps.next_node_or_end(flop, index, saved)
        assert terminal is not None, case["case_id"]


def test_postflop_continuation_takes_the_most_frequent_action(manifest):
    case = _postflop(manifest["cases"])[0]
    flop, index = ps.parse_source_hand_id(case["source_hand_id"])
    _, instance = ps.get_hand(flop, index)
    paths = [s["node_path"] for s in case["steps"]]
    after = case["steps"][paths.index(case["node_path"]) + 1:]
    for step in after:
        node = instance["nodes"]["" if step["node_path"] == "root" else step["node_path"]]
        best = max(range(len(node["a"])), key=lambda i: (node["f"][i], -i))
        assert step["action"] == node["a"][best]


def test_manifest_records_its_source(fixture, manifest):
    src = manifest["source"]
    assert src["solve_pack_id"] == ps.SOLVE_PACK_ID
    assert src["fixture"] == "loadtest/fixtures/play-hands.json"
    assert src["fixture_sha256"] == bes.fixture_sha256()
    assert manifest["seed"] == bes.DEFAULT_SEED


def test_an_impossible_quota_fails_clearly(fixture):
    quotas = dataclasses.replace(bes.DEFAULT_QUOTAS, acceptable=4, correct=8)
    with pytest.raises(bes.QuotaError, match="acceptable"):
        bes.build(fixture, seed=bes.DEFAULT_SEED, quotas=quotas)


def test_committed_eval_set_is_valid_on_its_own():
    """The committed manifest must stay valid even if the fixture changes."""
    manifest = json.loads(COMMITTED.read_text("utf8"))
    for case in manifest["cases"]:
        _check_case_against_pack(case)
    assert len(manifest["cases"]) == 120


# --------------------------------------------------------------------------
# #78: a fresh holdout, from fixture hands #61 never used
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def full(fixture):
    return bes.build_manifest(fixture)


def _fresh(full):
    return [c for c in full["cases"] if c["split"] == "fresh"]


def test_full_manifest_keeps_the_61_cases_byte_for_byte(manifest, full):
    assert full["cases"][:30] == manifest["cases"]
    assert full["format"] == "coach-eval-set:v4"
    assert full["seed"] == bes.DEFAULT_SEED


def test_fresh_holdout_is_thirty_cases_on_hands_61_never_saw(full):
    fresh = _fresh(full)
    assert len(fresh) == 30
    assert full["cases"][30:60] == fresh
    seen = {c["source_hand_id"] for c in full["cases"][:30]}
    seen |= {c["source_hand_id"] for c in bes.wide_cases(200, seed=bes.SEEN_WIDE_SEED, exclude=seen)}
    hands = {c["source_hand_id"] for c in fresh}
    assert len(hands) == 30
    assert not hands & seen


def test_fresh_case_ids_never_collide_with_the_61_ids(full):
    ids = [c["case_id"] for c in full["cases"]]
    assert len(set(ids)) == len(full["cases"]) == 120
    assert all(c["case_id"].startswith("fresh-") for c in _fresh(full))


def test_fresh_quotas(full):
    fresh = _fresh(full)
    pre = [c for c in fresh if c["street"] == "preflop"]
    assert sorted(c["preflop_slot"] for c in pre) == sorted(s[0] for s in bes.PREFLOP_SLOTS)
    post = _postflop(fresh)
    assert Counter(c["street"] for c in post) == {"flop": 8, "turn": 8, "river": 8}
    # The fixture's only acceptable options are all in the #61 set.
    assert Counter(c["verdict"] for c in post) == {"correct": 10, "inaccuracy": 7, "blunder": 7}
    correct = [c for c in post if c["verdict"] == "correct"]
    assert sum(c["chosen_is_best"] for c in correct) >= 3
    assert sum(not c["chosen_is_best"] for c in correct) >= 2


def test_fresh_cases_regrade_and_follow_the_branch(full):
    for case in _fresh(full):
        _check_case_against_pack(case)


def test_full_manifest_records_the_fresh_build(full):
    assert full["fresh"]["seed"] == bes.FRESH_SEED
    assert full["fresh"]["excludes"] == ["the 30 #61 cases", f"the #61 wide sample (seed {bes.SEEN_WIDE_SEED})"]


# --------------------------------------------------------------------------
# #81: a second fresh split, on fixture hands no earlier case or sample used
# --------------------------------------------------------------------------


def _fresh81(full):
    return [c for c in full["cases"] if c["split"] == "fresh81"]


def test_full_manifest_keeps_the_first_60_cases_byte_for_byte():
    committed_60 = json.loads(COMMITTED.read_text("utf8"))["cases"][:60]
    before = hashlib.sha256(bes.dumps({"cases": committed_60}).encode()).hexdigest()
    # Pinned before #81 extended the set.
    assert before == EXPECTED_FIRST_60_SHA256


def test_fresh81_is_thirty_cases_on_hands_no_earlier_case_or_sample_used(full):
    fresh81 = _fresh81(full)
    assert len(fresh81) == 30
    assert full["cases"][60:90] == fresh81
    earlier = full["cases"][:60]
    samples = bes.seen_wide_samples(earlier)
    # Without the fresh81 cases there is no #81 wide sample to rebuild.
    assert sorted(samples) == [78, 200]
    seen = {c["source_hand_id"] for c in earlier}
    for sample in samples.values():
        assert len(sample) == 200
        seen |= {c["source_hand_id"] for c in sample}
    hands = {c["source_hand_id"] for c in fresh81}
    assert len(hands) == 30
    assert not hands & seen


def test_seen_wide_samples_rebuild_the_78_sample_as_it_was_drawn(full):
    earlier = full["cases"][:60]
    old = {c["source_hand_id"] for c in earlier[:30]}
    w200 = bes.wide_cases(200, seed=200, exclude=old)
    w78 = bes.wide_cases(200, seed=78, exclude={c["source_hand_id"] for c in earlier}
                         | {c["source_hand_id"] for c in w200})
    samples = bes.seen_wide_samples(full["cases"])  # extra cases must not move them
    assert samples[200] == w200
    assert samples[78] == w78


def test_fresh81_ids_and_quotas(full):
    fresh81 = _fresh81(full)
    assert all(c["case_id"].startswith("fresh81-") for c in fresh81)
    pre = [c for c in fresh81 if c["street"] == "preflop"]
    assert sorted(c["preflop_slot"] for c in pre) == sorted(s[0] for s in bes.PREFLOP_SLOTS)
    post = _postflop(fresh81)
    assert Counter(c["street"] for c in post) == {"flop": 8, "turn": 8, "river": 8}
    assert Counter(c["verdict"] for c in post) == {"correct": 10, "inaccuracy": 7, "blunder": 7}
    correct = [c for c in post if c["verdict"] == "correct"]
    assert sum(c["chosen_is_best"] for c in correct) >= 3
    assert sum(not c["chosen_is_best"] for c in correct) >= 2


def test_fresh81_cases_regrade_and_follow_the_branch(full):
    for case in _fresh81(full):
        _check_case_against_pack(case)


def test_full_manifest_records_the_fresh81_build(full):
    assert full["fresh81"]["seed"] == bes.FRESH81_SEED == 81
    assert full["fresh81"]["excludes"] == [
        "the 30 #61 cases", "the 30 #78 fresh cases",
        f"the #61 wide sample (seed {bes.SEEN_WIDE_SEED})", f"the #78 wide sample (seed {bes.FRESH_SEED})",
    ]
    assert full["fresh"]["seed"] == bes.FRESH_SEED


def test_committed_eval_set_matches_the_builder_while_the_fixture_is_unchanged(full):
    committed = COMMITTED.read_text("utf8")
    recorded = json.loads(committed)["source"]["fixture_sha256"]
    current = hashlib.sha256(bes.FIXTURE.read_bytes()).hexdigest()
    if recorded != current:
        pytest.skip("fixture changed since the eval set was built; the committed set stands")
    assert committed == bes.dumps(full)


# --------------------------------------------------------------------------
# #83: a third fresh split, on hands no earlier case or wide sample used
# --------------------------------------------------------------------------

#: sha256 of ``dumps({"cases": cases[:90]})`` for the eval set #81 committed.
EXPECTED_FIRST_90_SHA256 = "a12af76cd0bba5d7b73676ac951644bb7197107c49a695447d1a4d44d5c20feb"


def _fresh83(full):
    return [c for c in full["cases"] if c["split"] == "fresh83"]


def test_full_manifest_keeps_the_first_90_cases_byte_for_byte(full):
    for cases in (json.loads(COMMITTED.read_text("utf8"))["cases"][:90], full["cases"][:90]):
        digest = hashlib.sha256(bes.dumps({"cases": cases}).encode()).hexdigest()
        assert digest == EXPECTED_FIRST_90_SHA256


def test_seen_wide_samples_rebuild_the_81_sample_as_it_was_drawn(full):
    first_90 = full["cases"][:90]
    samples = bes.seen_wide_samples(first_90)
    assert sorted(samples) == [78, 81, 200]
    exclude = {c["source_hand_id"] for c in first_90}
    exclude |= {c["source_hand_id"] for c in samples[200]} | {c["source_hand_id"] for c in samples[78]}
    assert samples[81] == bes.wide_cases(200, seed=81, exclude=exclude)
    # Later splits must not move any of them.
    assert bes.seen_wide_samples(full["cases"]) == samples


def test_fresh83_is_thirty_cases_on_hands_no_earlier_case_or_sample_used(full):
    fresh83 = _fresh83(full)
    assert len(fresh83) == 30
    assert full["cases"][90:] == fresh83
    earlier = full["cases"][:90]
    samples = bes.seen_wide_samples(earlier)
    seen = {c["source_hand_id"] for c in earlier}
    for sample in samples.values():
        assert len(sample) == 200
        seen |= {c["source_hand_id"] for c in sample}
    hands = {c["source_hand_id"] for c in fresh83}
    assert len(hands) == 30
    assert not hands & seen


def test_fresh83_ids_and_quotas(full):
    fresh83 = _fresh83(full)
    assert all(c["case_id"].startswith("fresh83-") for c in fresh83)
    pre = [c for c in fresh83 if c["street"] == "preflop"]
    assert sorted(c["preflop_slot"] for c in pre) == sorted(s[0] for s in bes.PREFLOP_SLOTS)
    post = _postflop(fresh83)
    assert Counter(c["street"] for c in post) == {"flop": 8, "turn": 8, "river": 8}
    assert Counter(c["verdict"] for c in post) == {"correct": 10, "inaccuracy": 7, "blunder": 7}
    correct = [c for c in post if c["verdict"] == "correct"]
    assert sum(c["chosen_is_best"] for c in correct) >= 3
    assert sum(not c["chosen_is_best"] for c in correct) >= 2


def test_fresh83_cases_regrade_and_follow_the_branch(full):
    for case in _fresh83(full):
        _check_case_against_pack(case)


def test_full_manifest_records_the_fresh83_build(full):
    assert full["format"] == "coach-eval-set:v4"
    assert full["fresh83"]["seed"] == bes.FRESH83_SEED == 83
    assert full["fresh83"]["excludes"] == [
        "the 30 #61 cases", "the 30 #78 fresh cases", "the 30 #81 fresh81 cases",
        f"the #61 wide sample (seed {bes.SEEN_WIDE_SEED})", f"the #78 wide sample (seed {bes.FRESH_SEED})",
        f"the #81 wide sample (seed {bes.FRESH81_SEED})",
    ]
    assert "pack hands" in full["fresh83"]["hand_pool"]
    assert full["fresh81"]["seed"] == bes.FRESH81_SEED


def test_pack_hands_is_seeded_fixture_shaped_and_skips_excluded_hands():
    exclude = {ps.source_hand_id("6s5d4h", i) for i in range(200)}
    a = bes.pack_hands(12, seed=5, exclude=exclude)
    assert a == bes.pack_hands(12, seed=5, exclude=exclude)
    hands = [h["source_hand_id"] for h in a["hands"]]
    assert len(set(hands)) == 12 and not set(hands) & exclude
    for hand in a["hands"]:
        steps = hand["steps"]
        assert steps[0]["node_path"] == "preflop" and steps[0]["action"] in ("r", "c")
        assert steps[1]["node_path"] == "root"
    # Every candidate built from the pool regrades against the pack.
    for case in bes.postflop_candidates(a)[:40]:
        _check_case_against_pack(case)
